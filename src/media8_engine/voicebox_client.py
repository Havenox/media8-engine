"""Typed HTTP client and revocable GPU session manager for the m8-voicebox satellite."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import httpx
from fastapi import HTTPException

from media8_engine.config import Settings
from media8_engine.job_queue import current_job
from media8_engine.scheduler import ResourceScheduler

logger = logging.getLogger(__name__)


class VoiceboxProxyError(RuntimeError):
    """Error raised when m8-voicebox returns a non-2xx response or fails."""

    def __init__(self, status_code: int, detail: Any) -> None:
        super().__init__(f"m8-voicebox HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


def _extract_error(resp: httpx.Response) -> Any:
    try:
        data = resp.json()
        if isinstance(data, dict) and "detail" in data:
            return data["detail"]
        return data
    except Exception:
        return (resp.text or resp.reason_phrase or "Erro no satélite m8-voicebox")[:400]


class VoiceboxSession:
    """Owns a revocable GPU session on m8-voicebox bound to a ResourceScheduler lease."""

    def __init__(self, settings: Settings, scheduler: ResourceScheduler) -> None:
        self.settings = settings
        self.scheduler = scheduler
        self.base = settings.voicebox_url.rstrip("/")
        self.timeout_sec = float(settings.voicebox_timeout_sec)
        self.session_state = settings.state_dir / "voicebox-gpu-session.json"
        self._client: httpx.AsyncClient | None = None

    def _headers(
        self,
        *,
        include_lease: bool = False,
        ephemeral: bool = False,
        extra: dict[str, str] | None = None,
    ) -> dict[str, str]:
        hdrs: dict[str, str] = {}
        if self.settings.voicebox_api_key.strip():
            hdrs["X-API-Key"] = self.settings.voicebox_api_key.strip()
        if include_lease:
            lease_id = self.scheduler.active_lease_id("m8-voicebox")
            if lease_id:
                hdrs["X-M8-Scheduler-Lease"] = lease_id
        if ephemeral:
            hdrs["X-M8-Ephemeral"] = "true"
        if extra:
            hdrs.update(extra)
        return hdrs

    def _mark_active(self) -> None:
        try:
            self.session_state.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.session_state.with_suffix(".tmp")
            tmp.write_text(json.dumps({"service": "m8-voicebox", "active": True}), encoding="utf-8")
            tmp.replace(self.session_state)
        except OSError:
            pass

    async def recover(self) -> None:
        """Drain lingering m8-voicebox VRAM if engine crashed during a previous window."""
        if not self.session_state.is_file():
            return
        try:
            await self.drain(wait_timeout=10.0)
        except Exception as exc:
            logger.warning("m8-voicebox recover drain failed: %s", exc)
        finally:
            self.session_state.unlink(missing_ok=True)

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(self.timeout_sec, connect=10.0))
        return self._client

    async def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any | None = None,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: Any | None = None,
        include_lease: bool = False,
        ephemeral: bool = False,
        timeout: float | None = None,
    ) -> Any:
        client = await self._get_client()
        if include_lease:
            self._mark_active()
        resp = await client.request(
            method,
            f"{self.base}{path}",
            json=json_body,
            params=params,
            data=data,
            files=files,
            headers=self._headers(include_lease=include_lease, ephemeral=ephemeral),
            timeout=timeout,
        )
        if not resp.is_success:
            raise VoiceboxProxyError(resp.status_code, _extract_error(resp))
        ct = resp.headers.get("content-type", "")
        if "application/json" in ct:
            return resp.json()
        return resp.content

    async def open_stream(
        self,
        method: str,
        path: str,
        *,
        json_body: Any | None = None,
        params: dict[str, Any] | None = None,
        include_lease: bool = False,
        ephemeral: bool = False,
    ) -> tuple[AsyncExitStack, httpx.Response]:
        stack = AsyncExitStack()
        client = await stack.enter_async_context(
            httpx.AsyncClient(timeout=httpx.Timeout(self.timeout_sec, connect=10.0))
        )
        if include_lease:
            self._mark_active()
        resp = await stack.enter_async_context(
            client.stream(
                method,
                f"{self.base}{path}",
                json=json_body,
                params=params,
                headers=self._headers(include_lease=include_lease, ephemeral=ephemeral),
            )
        )
        if not resp.is_success:
            raw = await resp.aread()
            await stack.aclose()
            try:
                detail = json.loads(raw.decode("utf-8", errors="replace")).get("detail", raw.decode("utf-8", "replace"))
            except Exception:
                detail = raw.decode("utf-8", errors="replace")[:400]
            raise VoiceboxProxyError(resp.status_code, detail)
        return stack, resp

    async def drain(self, *, wait_timeout: float = 30.0) -> dict[str, Any]:
        client = await self._get_client()
        resp = await client.post(
            f"{self.base}/internal/drain",
            params={"wait_timeout": wait_timeout},
            headers=self._headers(),
            timeout=wait_timeout + 15.0,
        )
        if not resp.is_success:
            raise VoiceboxProxyError(resp.status_code, _extract_error(resp))
        evidence = resp.json()
        if evidence.get("drained") is not True or int(evidence.get("active_gpu_calls") or 0) != 0:
            raise RuntimeError(f"m8-voicebox não confirmou drenagem completa da GPU: {evidence}")
        self.session_state.unlink(missing_ok=True)
        return evidence

    async def stop(self) -> dict[str, Any]:
        """Called by ResidentGpuLane when releasing the GPU window or on preemption."""
        if not self.session_state.is_file() and self._client is None:
            return {"worker_exited": True, "drained": True, "active_gpu_calls": 0}
        try:
            evidence = await self.drain(wait_timeout=30.0)
        finally:
            if self._client is not None and not self._client.is_closed:
                await self._client.aclose()
                self._client = None
        return {
            "worker_exited": True,
            "drained": evidence.get("drained", True),
            "active_gpu_calls": evidence.get("active_gpu_calls", 0),
            "satellite_drain_sec": evidence.get("drain_sec"),
            "vram_free_before_mib": evidence.get("vram_free_before_mib"),
            "vram_free_after_mib": evidence.get("vram_free_after_mib"),
            "unloaded_models": evidence.get("unloaded_models", []),
        }

    # ---------------- Core Satellite Operations ----------------

    async def poll_generation(self, generation_id: str) -> dict[str, Any]:
        execution = current_job.get()
        if execution is not None:
            execution.record_remote_job(generation_id)
        async with asyncio.timeout(self.timeout_sec):
            while True:
                if execution is not None:
                    try:
                        execution.checkpoint()
                    except BaseException:
                        try:
                            await self.request("POST", f"/generate/{generation_id}/cancel", timeout=10.0)
                        except Exception:
                            pass
                        raise
                gen = await self.request("GET", f"/history/{generation_id}", timeout=15.0)
                status = gen.get("status")
                if status == "completed":
                    return gen
                if status in ("failed", "cancelled"):
                    raise VoiceboxProxyError(500, gen.get("error") or f"Geração falhou ({status})")
                await asyncio.sleep(0.25)

    async def delete_generation(self, generation_id: str) -> bool:
        try:
            res = await self.request("DELETE", f"/internal/generations/{generation_id}", timeout=10.0)
            return bool(res.get("deleted", True))
        except VoiceboxProxyError:
            try:
                await self.request("DELETE", f"/history/{generation_id}", timeout=10.0)
                return True
            except Exception:
                return False
        except Exception:
            return False

    async def capabilities(self) -> dict[str, Any]:
        engines = await self.request("GET", "/engines")
        status = await self.request("GET", "/internal/status", timeout=10.0)
        models = await self.request("GET", "/models/status")
        return {"engines": engines, "status": status, "models": models}

    async def models_status(self) -> dict[str, Any]:
        return await self.request("GET", "/models/status")

    async def download_model(self, model_name: str) -> dict[str, Any]:
        return await self.request("POST", "/models/download", json_body={"model_name": model_name})

    async def load_model(self, model_name: str, *, include_lease: bool = True) -> dict[str, Any]:
        return await self.request(
            "POST",
            "/models/load",
            json_body={"model_name": model_name},
            include_lease=include_lease,
        )

    async def unload_model(self, model_name: str | None = None) -> dict[str, Any]:
        if model_name:
            return await self.request("POST", f"/models/{model_name}/unload")
        return await self.request("POST", "/models/unload")

    async def delete_model(self, model_name: str) -> dict[str, Any]:
        return await self.request("DELETE", f"/models/{model_name}")

    async def list_profiles(self) -> list[dict[str, Any]]:
        return await self.request("GET", "/profiles")

    async def get_profile(self, profile_id: str) -> dict[str, Any]:
        return await self.request("GET", f"/profiles/{profile_id}")

    async def create_profile(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request("POST", "/profiles", json_body=payload)

    async def update_profile(self, profile_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request("PUT", f"/profiles/{profile_id}", json_body=payload)

    async def delete_profile(self, profile_id: str) -> dict[str, Any]:
        return await self.request("DELETE", f"/profiles/{profile_id}")

    async def list_samples(self, profile_id: str) -> list[dict[str, Any]]:
        return await self.request("GET", f"/profiles/{profile_id}/samples")

    async def add_sample_bytes(self, profile_id: str, filename: str, content: bytes, reference_text: str) -> dict[str, Any]:
        return await self.request(
            "POST",
            f"/profiles/{profile_id}/samples",
            data={"reference_text": reference_text},
            files={"file": (filename, content, "audio/wav")},
        )

    async def add_sample_from_path(
        self,
        profile_id: str,
        *,
        source_path: str,
        reference_text: str,
        start_sec: float | None = None,
        end_sec: float | None = None,
    ) -> dict[str, Any]:
        return await self.request(
            "POST",
            f"/internal/profiles/{profile_id}/samples-from-path",
            json_body={
                "source_path": source_path,
                "reference_text": reference_text,
                "start_sec": start_sec,
                "end_sec": end_sec,
            },
        )

    async def delete_sample(self, sample_id: str) -> dict[str, Any]:
        return await self.request("DELETE", f"/profiles/samples/{sample_id}")

    async def describe_design(self, description: str) -> dict[str, Any]:
        return await self.request("POST", "/profiles/design/describe", json_body={"description": description})

    async def design_starting_points(self) -> Any:
        return await self.request("GET", "/profiles/design/starting-points")

    async def list_presets(self, engine: str) -> dict[str, Any]:
        return await self.request("GET", f"/profiles/presets/{engine}")

    async def set_profile_effects(self, profile_id: str, effects_chain: list[dict[str, Any]] | None) -> dict[str, Any]:
        return await self.request("PUT", f"/profiles/{profile_id}/effects", json_body={"effects_chain": effects_chain})

    async def export_profile(self, profile_id: str) -> tuple[AsyncExitStack, httpx.Response]:
        return await self.open_stream("GET", f"/profiles/{profile_id}/export")

    async def import_profile(self, filename: str, content: bytes) -> dict[str, Any]:
        return await self.request(
            "POST",
            "/profiles/import",
            files={"file": (filename, content, "application/zip")},
        )

    async def submit_generate(self, payload: dict[str, Any], *, include_lease: bool, ephemeral: bool = True) -> dict[str, Any]:
        return await self.request(
            "POST",
            "/generate",
            json_body=payload,
            include_lease=include_lease,
            ephemeral=ephemeral,
        )

    async def list_available_effects(self) -> dict[str, Any]:
        return await self.request("GET", "/effects/available")

    async def list_effect_presets(self) -> list[dict[str, Any]]:
        return await self.request("GET", "/effects/presets")

    async def create_effect_preset(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request("POST", "/effects/presets", json_body=payload)

    async def update_effect_preset(self, preset_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request("PUT", f"/effects/presets/{preset_id}", json_body=payload)

    async def delete_effect_preset(self, preset_id: str) -> dict[str, Any]:
        return await self.request("DELETE", f"/effects/presets/{preset_id}")

    async def open_audio_stream(self, generation_id: str, fmt: str = "wav") -> tuple[AsyncExitStack, httpx.Response]:
        if fmt in ("mp3", "flac", "opus"):
            return await self.open_stream("GET", f"/history/{generation_id}/export-audio", params={"format": fmt})
        return await self.open_stream("GET", f"/audio/{generation_id}")

    async def open_apply_effects_stream(
        self,
        *,
        source_path: str,
        effects_chain: list[dict[str, Any]] | None = None,
        preset_id: str | None = None,
    ) -> tuple[AsyncExitStack, httpx.Response]:
        return await self.open_stream(
            "POST",
            "/internal/audio/apply-effects-from-path",
            json_body={
                "source_path": source_path,
                "effects_chain": effects_chain,
                "preset_id": preset_id,
            },
        )

    # ---------------- Stories (Multi-Track) ----------------

    async def list_stories(self) -> list[dict[str, Any]]:
        return await self.request("GET", "/stories")

    async def get_story(self, story_id: str) -> dict[str, Any]:
        return await self.request("GET", f"/stories/{story_id}")

    async def create_story(self, name: str, description: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name}
        if description is not None:
            payload["description"] = description
        return await self.request("POST", "/stories", json_body=payload)

    async def update_story(self, story_id: str, name: str, description: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name}
        if description is not None:
            payload["description"] = description
        return await self.request("PUT", f"/stories/{story_id}", json_body=payload)

    async def delete_story(self, story_id: str) -> dict[str, Any]:
        return await self.request("DELETE", f"/stories/{story_id}")

    async def add_story_item(
        self,
        story_id: str,
        *,
        generation_id: str,
        start_time_ms: int | None = None,
        track: int = 0,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"generation_id": generation_id, "track": track}
        if start_time_ms is not None:
            payload["start_time_ms"] = start_time_ms
        return await self.request("POST", f"/stories/{story_id}/items", json_body=payload)

    async def remove_story_item(self, story_id: str, item_id: str) -> dict[str, Any]:
        return await self.request("DELETE", f"/stories/{story_id}/items/{item_id}")

    async def update_story_item_times(self, story_id: str, updates: list[dict[str, Any]]) -> dict[str, Any]:
        return await self.request("PUT", f"/stories/{story_id}/items/times", json_body={"updates": updates})

    async def reorder_story_items(self, story_id: str, generation_ids: list[str]) -> list[dict[str, Any]]:
        return await self.request("PUT", f"/stories/{story_id}/items/reorder", json_body={"generation_ids": generation_ids})

    async def move_story_item(
        self,
        story_id: str,
        item_id: str,
        *,
        start_time_ms: int,
        track: int,
    ) -> dict[str, Any]:
        return await self.request(
            "PUT",
            f"/stories/{story_id}/items/{item_id}/move",
            json_body={"start_time_ms": start_time_ms, "track": track},
        )

    async def trim_story_item(
        self,
        story_id: str,
        item_id: str,
        *,
        trim_start_ms: int,
        trim_end_ms: int,
    ) -> dict[str, Any]:
        return await self.request(
            "PUT",
            f"/stories/{story_id}/items/{item_id}/trim",
            json_body={"trim_start_ms": trim_start_ms, "trim_end_ms": trim_end_ms},
        )

    async def set_story_item_volume(self, story_id: str, item_id: str, volume: float) -> dict[str, Any]:
        return await self.request("PUT", f"/stories/{story_id}/items/{item_id}/volume", json_body={"volume": volume})

    async def split_story_item(self, story_id: str, item_id: str, split_time_ms: int) -> list[dict[str, Any]]:
        return await self.request(
            "POST",
            f"/stories/{story_id}/items/{item_id}/split",
            json_body={"split_time_ms": split_time_ms},
        )

    async def duplicate_story_item(self, story_id: str, item_id: str) -> dict[str, Any]:
        return await self.request("POST", f"/stories/{story_id}/items/{item_id}/duplicate")

    async def set_story_item_version(self, story_id: str, item_id: str, version_id: str | None) -> dict[str, Any]:
        return await self.request("PUT", f"/stories/{story_id}/items/{item_id}/version", json_body={"version_id": version_id})

    async def open_story_export_stream(
        self,
        story_id: str,
        *,
        fmt: str = "mp3",
        chapters: str = "none",
    ) -> tuple[AsyncExitStack, httpx.Response]:
        return await self.open_stream(
            "GET",
            f"/stories/{story_id}/export-audio",
            params={"format": fmt, "chapters": chapters},
        )

    # ---------------- Dubbing (Video & Audio) ----------------

    async def dub_capabilities(self) -> dict[str, Any]:
        return await self.request("GET", "/dub/capabilities")

    async def dub_models(self) -> dict[str, Any]:
        return await self.request("GET", "/dub/models")

    async def dub_install_model(self, name: str) -> dict[str, Any]:
        return await self.request("POST", f"/dub/models/{name}/install")

    async def dub_delete_model(self, name: str) -> dict[str, Any]:
        return await self.request("DELETE", f"/dub/models/{name}")

    async def create_dub_project(
        self,
        payload: dict[str, Any],
        *,
        include_lease: bool = True,
        ephemeral: bool = True,
    ) -> dict[str, Any]:
        return await self.request(
            "POST",
            "/dub/projects",
            json_body=payload,
            include_lease=include_lease,
            ephemeral=ephemeral,
        )

    async def list_dub_projects(self) -> dict[str, Any]:
        return await self.request("GET", "/dub/projects")

    async def get_dub_project(self, dub_project_id: str) -> dict[str, Any]:
        return await self.request("GET", f"/dub/projects/{dub_project_id}")

    async def patch_dub_project(self, dub_project_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        return await self.request("PATCH", f"/dub/projects/{dub_project_id}", json_body=patch)

    async def delete_dub_project(self, dub_project_id: str) -> dict[str, Any]:
        try:
            return await self.request("DELETE", f"/internal/dub/projects/{dub_project_id}", timeout=15.0)
        except VoiceboxProxyError:
            return await self.request("DELETE", f"/dub/projects/{dub_project_id}", timeout=15.0)

    async def get_dub_lines(
        self,
        dub_project_id: str,
        *,
        lang: str | None = None,
        only_issues: bool = False,
        fmt: str = "json",
    ) -> Any:
        params: dict[str, Any] = {"only_issues": only_issues, "format": fmt}
        if lang:
            params["lang"] = lang
        return await self.request("GET", f"/dub/projects/{dub_project_id}/lines", params=params)

    async def patch_dub_lines(self, dub_project_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return await self.request("PATCH", f"/dub/projects/{dub_project_id}/lines", json_body=body)

    async def import_dub_subtitles(self, dub_project_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return await self.request("POST", f"/dub/projects/{dub_project_id}/subtitles", json_body=body)

    async def start_dub_translate(self, dub_project_id: str, body: dict[str, Any], *, include_lease: bool = True) -> dict[str, Any]:
        return await self.request("POST", f"/dub/projects/{dub_project_id}/translate", json_body=body, include_lease=include_lease)

    async def start_dub_shorten(self, dub_project_id: str, body: dict[str, Any], *, include_lease: bool = True) -> dict[str, Any]:
        return await self.request("POST", f"/dub/projects/{dub_project_id}/shorten", json_body=body, include_lease=include_lease)

    async def paste_dub_text(self, dub_project_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return await self.request("POST", f"/dub/projects/{dub_project_id}/paste", json_body=body)

    async def start_dub_generate(self, dub_project_id: str, body: dict[str, Any], *, include_lease: bool = True) -> dict[str, Any]:
        return await self.request("POST", f"/dub/projects/{dub_project_id}/generate", json_body=body, include_lease=include_lease)

    async def get_dub_plan(self, dub_project_id: str, *, language: str | None = None) -> dict[str, Any]:
        params = {"language": language} if language else None
        return await self.request("GET", f"/dub/projects/{dub_project_id}/plan", params=params)

    async def start_dub_export(self, dub_project_id: str, body: dict[str, Any], *, include_lease: bool = False) -> dict[str, Any]:
        return await self.request("POST", f"/dub/projects/{dub_project_id}/export", json_body=body, include_lease=include_lease)

    async def open_dub_export_stream(self, export_id: str) -> tuple[AsyncExitStack, httpx.Response]:
        return await self.open_stream("GET", f"/dub/exports/{export_id}/file")

    async def list_dub_speakers(self, dub_project_id: str) -> dict[str, Any]:
        return await self.request("GET", f"/dub/projects/{dub_project_id}/speakers")

    async def patch_dub_speaker(self, dub_project_id: str, speaker_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return await self.request("PATCH", f"/dub/projects/{dub_project_id}/speakers/{speaker_id}", json_body=body)

    async def save_dub_speaker_voice(self, dub_project_id: str, speaker_id: str, name: str) -> dict[str, Any]:
        return await self.request("POST", f"/dub/projects/{dub_project_id}/speakers/{speaker_id}/save-voice", json_body={"name": name})

    async def get_dub_job(self, job_id: str) -> dict[str, Any]:
        return await self.request("GET", f"/dub/jobs/{job_id}", timeout=15.0)

    async def cancel_dub_job(self, job_id: str) -> dict[str, Any]:
        return await self.request("POST", f"/dub/jobs/{job_id}/cancel", timeout=15.0)

    async def resume_dub_job(self, job_id: str, *, include_lease: bool = True) -> dict[str, Any]:
        return await self.request("POST", f"/dub/jobs/{job_id}/resume", include_lease=include_lease, timeout=15.0)

    async def poll_dub_job(self, job_id: str) -> dict[str, Any]:
        execution = current_job.get()
        if execution is not None:
            execution.record_remote_job(job_id)
        async with asyncio.timeout(self.timeout_sec):
            while True:
                if execution is not None:
                    try:
                        execution.checkpoint()
                    except BaseException:
                        try:
                            await self.cancel_dub_job(job_id)
                        except Exception:
                            pass
                        raise
                job = await self.get_dub_job(job_id)
                status = job.get("status")
                if status in ("done", "completed"):
                    return job
                if status in ("failed", "error", "cancelled"):
                    raise VoiceboxProxyError(500, job.get("error") or f"Dubbing job falhou ({status})")
                await asyncio.sleep(0.5)

    # ---------------- Captures & Personality ----------------

    async def list_captures(self, *, source: str | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if source:
            params["source"] = source
        return await self.request("GET", "/captures", params=params)

    async def get_capture(self, capture_id: str) -> dict[str, Any]:
        return await self.request("GET", f"/captures/{capture_id}")

    async def delete_capture(self, capture_id: str) -> dict[str, Any]:
        return await self.request("DELETE", f"/captures/{capture_id}")

    async def download_capture_audio(self, capture_id: str) -> bytes:
        res = await self.request("GET", f"/captures/{capture_id}/audio")
        if isinstance(res, (bytes, bytearray)):
            return bytes(res)
        raise VoiceboxProxyError(500, "Captura retornou payload não-binário.")

    async def refine_capture(self, capture_id: str, body: dict[str, Any] | None = None, *, include_lease: bool = True) -> dict[str, Any]:
        return await self.request(
            "POST",
            f"/captures/{capture_id}/refine",
            json_body=body or {},
            include_lease=include_lease,
        )

    async def compose_personality(self, profile_id: str, *, include_lease: bool = True) -> dict[str, Any]:
        return await self.request("POST", f"/profiles/{profile_id}/compose", include_lease=include_lease)

    async def rewrite_personality(
        self,
        profile_id: str,
        *,
        text: str,
        model_size: str | None = None,
        include_lease: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"text": text}
        if model_size:
            payload["model_size"] = model_size
        return await self.request(
            "POST",
            f"/internal/profiles/{profile_id}/rewrite",
            json_body=payload,
            include_lease=include_lease,
        )

    # ---------------- Structured Stories (História Estruturada — /scripts/*) ----------------

    async def get_script_settings(self) -> dict[str, Any]:
        return await self.request("GET", "/scripts/settings")

    async def update_script_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request("PUT", "/scripts/settings", json_body=payload)

    async def list_scripts(self) -> Any:
        return await self.request("GET", "/scripts")

    async def create_script(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request("POST", "/scripts", json_body=payload)

    async def get_script(self, script_id: str) -> dict[str, Any]:
        return await self.request("GET", f"/scripts/{script_id}")

    async def update_script(self, script_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request("PATCH", f"/scripts/{script_id}", json_body=payload)

    async def delete_script(self, script_id: str) -> dict[str, Any]:
        return await self.request("DELETE", f"/scripts/{script_id}")

    async def preview_script_split(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request("POST", "/scripts/preview-split", json_body=payload)

    async def split_script(self, script_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.request("POST", f"/scripts/{script_id}/split", json_body=payload)

    async def update_script_block(
        self,
        script_id: str,
        block_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return await self.request("PATCH", f"/scripts/{script_id}/blocks/{block_id}", json_body=payload)

    async def bulk_update_script_blocks(
        self,
        script_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        return await self.request("POST", f"/scripts/{script_id}/blocks/bulk-update", json_body=payload)

    async def split_script_block(
        self,
        script_id: str,
        block_id: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self.request(
            "POST",
            f"/scripts/{script_id}/blocks/{block_id}/split",
            json_body=payload or {},
        )

    async def merge_script_blocks(
        self,
        script_id: str,
        block_id: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self.request(
            "POST",
            f"/scripts/{script_id}/blocks/{block_id}/merge",
            json_body=payload or {},
        )

    async def reorder_script_blocks(
        self,
        script_id: str,
        block_ids: list[str],
    ) -> dict[str, Any]:
        return await self.request(
            "PUT",
            f"/scripts/{script_id}/blocks/reorder",
            json_body={"block_ids": block_ids},
        )

    async def delete_script_block(self, script_id: str, block_id: str) -> dict[str, Any]:
        return await self.request("DELETE", f"/scripts/{script_id}/blocks/{block_id}")

    async def render_script(
        self,
        script_id: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self.request(
            "POST",
            f"/scripts/{script_id}/render",
            json_body=payload if payload is not None else {"all_pending": True},
        )

    async def cancel_script(self, script_id: str) -> dict[str, Any]:
        return await self.request("POST", f"/scripts/{script_id}/cancel")

    async def regenerate_script_block(
        self,
        script_id: str,
        block_id: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self.request(
            "POST",
            f"/scripts/{script_id}/blocks/{block_id}/regenerate",
            json_body=payload or {},
        )

    async def open_script_export_stream(
        self,
        script_id: str,
        *,
        fmt: str = "mp3",
        chapters: str = "none",
    ) -> tuple[AsyncExitStack, httpx.Response]:
        return await self.open_stream(
            "GET",
            f"/scripts/{script_id}/export-audio",
            params={"format": fmt, "chapters": chapters},
        )
