"""Testes de contrato e integração da engine com o satélite m8-voicebox (Fase 2)."""

from __future__ import annotations

import asyncio
import json
import wave
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from media8_engine import clients
from media8_engine.api import create_app
from media8_engine.config import Settings
from media8_engine.gpu_lock import GpuLockManager
from media8_engine.mcp_gateway import create_mcp_server
from media8_engine.resident_gpu import ResidentGpuLane
from media8_engine.scheduler import ResourceScheduler
from media8_engine.voicebox_client import VoiceboxProxyError, VoiceboxSession
from media8_engine.voicebox_service import VoiceboxService


def _make_wav_bytes(duration_sec: float = 0.25, sr: int = 24000) -> bytes:
    buf = BytesIO()
    nframes = int(duration_sec * sr)
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\x01\x00" * nframes)
    return buf.getvalue()


class _FakeVoiceboxTransport:
    """In-memory mock server simulating m8-voicebox HTTP API and security contracts."""

    def __init__(self, expected_api_key: str = "sat-key") -> None:
        self.expected_api_key = expected_api_key
        self.calls: list[tuple[str, str, dict[str, str]]] = []
        self.profiles: dict[str, dict[str, Any]] = {
            "p-clone": {
                "id": "p-clone",
                "name": "Narrador",
                "language": "pt",
                "voice_type": "cloned",
                "default_engine": "omnivoice",
                "default_model_size": "1.7B",
            },
            "p-kokoro": {
                "id": "p-kokoro",
                "name": "AlexKokoro",
                "language": "pt",
                "voice_type": "preset",
                "preset_engine": "kokoro",
                "preset_voice_id": "pm_alex",
                "default_engine": "kokoro",
            },
        }
        self.presets: list[dict[str, Any]] = [
            {"id": "fx-1", "name": "Podcast", "effects_chain": [{"type": "highpass", "enabled": True, "params": {"cutoff_frequency_hz": 75.0}}]}
        ]
        self.generations: dict[str, dict[str, Any]] = {}
        self._gen_seq = 0
        self.deleted_generations: list[str] = []
        self.deleted_stories: list[str] = []
        self.deleted_dub_projects: list[str] = []
        self.generated_texts: list[str] = []
        self.stories: dict[str, dict[str, Any]] = {}
        self.dub_projects: dict[str, dict[str, Any]] = {}
        self.captures: dict[str, dict[str, Any]] = {
            "cap-1": {
                "id": "cap-1",
                "source": "mic",
                "transcript_raw": "ola ether",
                "transcript_refined": "Olá Ether",
            }
        }
        self.drained_count = 0
        self.fail_on_poll = False
        self.wav_bytes = _make_wav_bytes()
        self.story_wav_bytes = _make_wav_bytes(duration_sec=0.35)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        hdrs = {k.lower(): v for k, v in request.headers.items()}
        self.calls.append((request.method, path, hdrs))

        if path.startswith("/internal/") and self.expected_api_key:
            if hdrs.get("x-api-key") != self.expected_api_key:
                return httpx.Response(401, json={"detail": "Invalid API key"})
        if "x-m8-scheduler-lease" in hdrs and self.expected_api_key:
            if hdrs.get("x-api-key") != self.expected_api_key:
                return httpx.Response(401, json={"detail": "Valid X-API-Key required"})

        if path == "/health":
            return httpx.Response(200, json={"status": "healthy", "gpu_name": "RTX 5070", "vram_free_mb": 10900, "worker_active": False})
        if path == "/internal/status":
            return httpx.Response(200, json={"active_gpu_calls": 0, "loaded_models": []})
        if path == "/internal/drain" and request.method == "POST":
            self.drained_count += 1
            return httpx.Response(200, json={"drained": True, "active_gpu_calls": 0, "drain_sec": 0.05, "vram_free_before_mib": 7000, "vram_free_after_mib": 10900, "unloaded_models": ["OmniVoiceBackend"]})
        if path == "/engines":
            return httpx.Response(200, json={"engines": ["omnivoice", "qwen", "kokoro"]})
        if path == "/models/status":
            return httpx.Response(200, json={"models": [{"model_name": "omnivoice", "downloaded": True, "loaded": False}]})
        if path == "/profiles" and request.method == "GET":
            return httpx.Response(200, json=list(self.profiles.values()))
        if path.startswith("/profiles/") and request.method == "GET":
            pid = path.split("/")[2]
            if pid not in self.profiles:
                return httpx.Response(404, json={"detail": "Not found"})
            return httpx.Response(200, json=self.profiles[pid])
        if path == "/effects/available":
            return httpx.Response(200, json={"effects": [{"type": "highpass"}]})
        if path == "/effects/presets" and request.method == "GET":
            return httpx.Response(200, json=self.presets)
        if path == "/generate" and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            self.generated_texts.append(body["text"])
            self._gen_seq += 1
            gid = f"gen-{self._gen_seq}"
            self.generations[gid] = {
                "id": gid,
                "profile_id": body["profile_id"],
                "engine": body.get("engine") or self.profiles[body["profile_id"]].get("default_engine"),
                "model_size": body.get("model_size"),
                "language": body.get("language", "pt"),
                "seed": body.get("seed"),
                "status": "failed" if self.fail_on_poll else "completed",
                "error": "Falha simulada" if self.fail_on_poll else None,
                "duration": 0.25,
                "sample_rate": 24000,
            }
            return httpx.Response(200, json=self.generations[gid])
        if path.startswith("/history/") and request.method == "GET":
            gid = path.split("/")[2]
            return httpx.Response(200, json=self.generations[gid])
        if path.startswith("/audio/") and request.method == "GET":
            return httpx.Response(200, content=self.wav_bytes, headers={"Content-Type": "audio/wav"})
        if path.startswith("/internal/generations/") and request.method == "DELETE":
            gid = path.split("/")[3]
            self.deleted_generations.append(gid)
            self.generations.pop(gid, None)
            return httpx.Response(200, json={"deleted": True, "id": gid})
        if path == "/internal/audio/apply-effects-from-path" and request.method == "POST":
            return httpx.Response(200, content=self.wav_bytes, headers={"Content-Type": "audio/wav"})
        if path.endswith("/samples-from-path") and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={"id": "samp-1", "reference_text": body["reference_text"]})
        if path.endswith("/samples") and request.method == "POST":
            return httpx.Response(200, json={"id": "samp-up", "profile_id": path.split("/")[2]})
        if path == "/stories" and request.method == "GET":
            return httpx.Response(200, json=list(self.stories.values()))
        if path == "/stories" and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            sid = "story-1"
            self.stories[sid] = {"id": sid, "name": body["name"], "items": []}
            return httpx.Response(200, json=self.stories[sid])
        if path.endswith("/export-audio") and path.startswith("/stories/") and request.method == "GET":
            return httpx.Response(200, content=self.story_wav_bytes, headers={"Content-Type": "audio/wav"})
        if path.startswith("/stories/") and request.method == "GET":
            sid = path.split("/")[2]
            return httpx.Response(200, json=self.stories[sid])
        if path.startswith("/stories/") and request.method == "DELETE" and "/items/" not in path:
            sid = path.split("/")[2]
            self.deleted_stories.append(sid)
            self.stories.pop(sid, None)
            return httpx.Response(200, json={"message": "deleted"})
        if path.endswith("/items") and path.startswith("/stories/") and request.method == "POST":
            sid = path.split("/")[2]
            body = json.loads(request.content.decode("utf-8"))
            item = {"id": "item-1", "story_id": sid, "generation_id": body["generation_id"], "track": body.get("track", 0)}
            self.stories[sid]["items"].append(item)
            return httpx.Response(200, json=item)
        if path == "/dub/capabilities":
            return httpx.Response(200, json={"ffmpeg": True})
        if path == "/dub/models":
            return httpx.Response(200, json={"models": []})
        if path == "/dub/projects" and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            dpid = "dub-1"
            self.dub_projects[dpid] = {"id": dpid, "source_path": body["path"], "target_languages": body.get("target_languages", [])}
            return httpx.Response(200, json={"project": self.dub_projects[dpid], "job": {"id": "djob-1", "status": "done"}})
        if path == "/dub/projects" and request.method == "GET":
            return httpx.Response(200, json={"projects": list(self.dub_projects.values())})
        if path.startswith("/dub/projects/") and path.endswith("/translate") and request.method == "POST":
            return httpx.Response(200, json={"id": "djob-tr", "status": "done"})
        if path.startswith("/dub/projects/") and path.endswith("/generate") and request.method == "POST":
            return httpx.Response(200, json={"id": "djob-gen", "status": "done"})
        if path.startswith("/dub/projects/") and path.endswith("/export") and request.method == "POST":
            return httpx.Response(200, json={"export": {"id": "dexp-1", "format": "mp4"}, "job": {"id": "djob-exp", "status": "done"}})
        if path.startswith("/dub/projects/") and request.method == "GET":
            dpid = path.split("/")[3]
            return httpx.Response(200, json=self.dub_projects[dpid])
        if path == "/dub/exports/dexp-1/file" and request.method == "GET":
            return httpx.Response(200, content=b"\x00\x00\x00\x18ftypmp42" + b"0" * 64, headers={"Content-Type": "video/mp4"})
        if path.startswith("/internal/dub/projects/") and request.method == "DELETE":
            dpid = path.split("/")[4]
            self.deleted_dub_projects.append(dpid)
            self.dub_projects.pop(dpid, None)
            return httpx.Response(200, json={"deleted": True, "id": dpid})
        if path == "/captures" and request.method == "GET":
            return httpx.Response(200, json={"items": list(self.captures.values()), "total": len(self.captures)})
        if path == "/captures/cap-1" and request.method == "GET":
            return httpx.Response(200, json=self.captures["cap-1"])
        if path == "/captures/cap-1/audio" and request.method == "GET":
            return httpx.Response(200, content=self.wav_bytes, headers={"Content-Type": "audio/wav"})
        if path == "/captures/cap-1/refine" and request.method == "POST":
            return httpx.Response(200, json={**self.captures["cap-1"], "transcript_refined": "Olá, Éter."})
        if path.endswith("/compose") and path.startswith("/profiles/") and request.method == "POST":
            return httpx.Response(200, json={"text": "Sistemas nominais na linha.", "model_size": "0.6B"})
        if path.endswith("/rewrite") and path.startswith("/internal/profiles/") and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={"text": f"[persona] {body['text']}", "model_size": "0.6B"})
        return httpx.Response(404, json={"detail": f"unhandled {request.method} {path}"})


def _patch_httpx(monkeypatch: pytest.MonkeyPatch, fake: _FakeVoiceboxTransport) -> None:
    transport = httpx.MockTransport(fake.handler)
    orig_client = httpx.AsyncClient

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("media8_engine.voicebox_client.httpx.AsyncClient", _patched_client)
    monkeypatch.setattr("media8_engine.clients.httpx.AsyncClient", _patched_client)


def test_probe_satellites_includes_7_satellites_and_voicebox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeVoiceboxTransport()
    _patch_httpx(monkeypatch, fake)
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        voicebox_url="http://m8-voicebox:17493",
        voicebox_api_key="sat-key",
    )
    res = asyncio.run(clients.probe_satellites(cfg))
    assert set(res) == {"bgremover", "whisperx", "rea_video", "hf_studio", "hf_renderer", "downloader", "voicebox"}
    assert res["voicebox"]["reachable"] is True
    assert res["voicebox"]["gpu_name"] == "RTX 5070"


def test_voice_generate_portaria_ephemeral_cleanup_on_success_and_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakeVoiceboxTransport()
    _patch_httpx(monkeypatch, fake)
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        voicebox_url="http://m8-voicebox:17493",
        voicebox_api_key="sat-key",
        media_portaria_mode="active",
        media_portaria_audio_policy="role_based",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        # 1. GPU engine (omnivoice) -> inbox (FLAC) + lease header + ephemeral delete
        r_ok = client.post(
            "/v1/voice/generate",
            json={
                "profile_name": "Narrador",
                "text": "Teste na Portaria.",
                "engine": "omnivoice",
                "project_id": "proj-voz",
                "target": "inbox",
                "filename": "narracao.wav",
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        data = r_ok.json()
        assert data["stored_path"] == "inbox/narracao.flac"
        assert data["profile"] == "audio_flac"
        assert data["ephemeral"] is True
        assert "gen-1" in fake.deleted_generations

        # Verify X-M8-Scheduler-Lease + X-API-Key were passed on /generate
        gen_calls = [c for c in fake.calls if c[1] == "/generate"]
        assert gen_calls[0][2].get("x-m8-scheduler-lease")
        assert gen_calls[0][2].get("x-api-key") == "sat-key"
        assert (cfg.projects_dir / "proj-voz" / "recipe" / "voice_generations.json").is_file()

        # 2. CPU engine (kokoro) -> hf_assets (Opus) + NO GPU lease header
        r_cpu = client.post(
            "/v1/voice/generate",
            json={
                "profile_name": "AlexKokoro",
                "text": "Linha em CPU.",
                "engine": "kokoro",
                "project_id": "proj-voz",
                "target": "hf_assets",
                "subdir": "voice",
                "filename": "linha_cpu.wav",
            },
        )
        assert r_cpu.status_code == 200, r_cpu.text
        assert r_cpu.json()["stored_path"] == "hf/assets/voice/linha_cpu.ogg"
        assert r_cpu.json()["profile"] == "audio_opus"
        gen_calls = [c for c in fake.calls if c[1] == "/generate"]
        assert "x-m8-scheduler-lease" not in gen_calls[-1][2]
        assert "gen-2" in fake.deleted_generations

        # 3. Failure in generation -> STILL deletes ephemeral gen-3
        fake.fail_on_poll = True
        r_fail = client.post(
            "/v1/voice/generate",
            json={
                "profile_name": "Narrador",
                "text": "Vai falhar.",
                "engine": "omnivoice",
                "project_id": "proj-voz",
            },
        )
        assert r_fail.status_code == 500
        assert "gen-3" in fake.deleted_generations


def test_voice_resident_lane_preemption_and_confirmed_drain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeVoiceboxTransport()
    _patch_httpx(monkeypatch, fake)
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        voicebox_url="http://m8-voicebox:17493",
        voicebox_api_key="sat-key",
    )

    async def scenario():
        sched = ResourceScheduler(tmp_path / "state")
        sess = VoiceboxSession(cfg, sched)
        lane = ResidentGpuLane(sched, "m8-voicebox", 10.0, sess.stop)
        svc = VoiceboxService(cfg, sched, lane, asyncio.Semaphore(2), sess)
        res = await svc.generate_batch(
            items=[{"profile_id": "p-clone", "text": "Um"}, {"profile_id": "p-clone", "text": "Dois"}],
            project_id="proj-lote",
            target="hf_assets",
            portaria_normalize="off",
        )
        assert res["count"] == 2
        assert len(fake.deleted_generations) == 2
        # Closing lane triggers drain with active_gpu_calls == 0 confirmation
        await lane.close()
        assert fake.drained_count == 1

    asyncio.run(scenario())


def test_voice_async_idempotency_and_core_mcp_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeVoiceboxTransport()
    _patch_httpx(monkeypatch, fake)
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        voicebox_url="http://m8-voicebox:17493",
        voicebox_api_key="sat-key",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        # Plano 017 request_id idempotency on /v1/voice/generate
        body = {"profile_id": "p-kokoro", "text": "Idempotente", "engine": "kokoro"}
        t1 = client.post("/v1/voice/generate?async_job=true&request_id=req-voice-1", json=body)
        t2 = client.post("/v1/voice/generate?async_job=true&request_id=req-voice-1", json=body)
        assert t1.status_code == 202 and t2.status_code == 202
        assert t1.json()["job_id"] == t2.json()["job_id"]

        # Effects zero-copy CPU bypass
        src_file = cfg.projects_dir / "proj-fx" / "inbox" / "raw.wav"
        src_file.parent.mkdir(parents=True, exist_ok=True)
        src_file.write_bytes(_make_wav_bytes())
        r_fx = client.post(
            "/v1/voice/audio/apply-effects",
            json={"project_id": "proj-fx", "source_rel": "inbox/raw.wav", "preset_id": "fx-1", "filename": "raw_fx.wav"},
        )
        assert r_fx.status_code == 200
        assert r_fx.json()["stored_path"] == "hf/assets/voice/raw_fx.wav"

        # MCP exposes 4 core voice tools (42 + 4 = 46)
        hdr = {"Accept": "application/json, text/event-stream"}
        client.post(
            "/mcp/",
            headers=hdr,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1.0"}}},
        )
        tools = {
            t["name"]
            for t in client.post("/mcp/", headers=hdr, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}).json()["result"]["tools"]
        }
        assert {"m8_voice_models", "m8_voice_profiles", "m8_voice_generate", "m8_voice_effects", "m8_voice_stories", "m8_voice_scripts", "m8_voice_dub", "m8_voice_captures"} <= tools
        assert len(tools) == 56


def test_voice_brand_kit_phonetic_glossary_stories_dubbing_and_captures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakeVoiceboxTransport()
    _patch_httpx(monkeypatch, fake)
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        voicebox_url="http://m8-voicebox:17493",
        voicebox_api_key="sat-key",
        media_portaria_mode="active",
        media_portaria_audio_policy="role_based",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        # 1. Create Brand-Kit with canonical v2 voice block + phonetic_glossary
        bk_dir = cfg.library_dir / "brand-kits"
        bk_dir.mkdir(parents=True, exist_ok=True)
        (bk_dir / "ether2050.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "id": "ether2050",
                    "version": "1.0.0",
                    "type": "Brand-Kit",
                    "identity_tokens": {"primary": "#00E5FF"},
                    "editorial_defaults": {"reel": {}},
                    "voice": {
                        "profile_id": "p-clone",
                        "default_engine": "omnivoice",
                        "default_model_size": "1.7B",
                        "language": "pt",
                        "effects_preset_id": "fx-1",
                        "max_chunk_chars": 280,
                        "crossfade_ms": 40,
                        "phonetic_glossary": {"Ether": "Éter", "slimes": "eslaimes"},
                    },
                }
            ),
            encoding="utf-8",
        )
        r_bk = client.post(
            "/v1/voice/generate",
            json={
                "brand_kit_id": "ether2050",
                "text": "Ether combate slimes sem alterar ethernet.",
                "project_id": "proj-ether",
                "target": "hf_assets",
                "filename": "ep01.wav",
            },
        )
        assert r_bk.status_code == 200, r_bk.text
        assert fake.generated_texts[-1] == "Éter combate eslaimes sem alterar ethernet."
        assert r_bk.json()["voice"]["glossary_applied"] is True
        assert r_bk.json()["voice"]["profile_id"] == "p-clone"

        # 2. Stories: create -> add generated item -> export to Portaria with delete_after_export
        st = client.post("/v1/voice/stories", json={"name": "Podcast EP01"}).json()
        it = client.post(
            f"/v1/voice/stories/{st['id']}/items",
            json={"profile_id": "p-kokoro", "text": "Abertura.", "engine": "kokoro", "track": 0},
        )
        assert it.status_code == 200, it.text
        ex_st = client.post(
            f"/v1/voice/stories/{st['id']}/export",
            json={"project_id": "proj-ether", "target": "hf_assets", "format": "wav", "filename": "story_mix.wav", "delete_after_export": True},
        )
        assert ex_st.status_code == 200, ex_st.text
        assert ex_st.json()["stored_path"] == "hf/assets/voice/story_mix.ogg"
        assert "story-1" in fake.deleted_stories

        # 3. Dubbing zero-copy (/data/m8studio:ro) + translate + export + ephemeral cleanup
        raw_vid = cfg.projects_dir / "proj-dub" / "inbox" / "clip.mp4"
        raw_vid.parent.mkdir(parents=True, exist_ok=True)
        raw_vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        dp = client.post(
            "/v1/voice/dub/projects",
            json={"project_id": "proj-dub", "relative_path": "inbox/clip.mp4", "target_languages": ["en"]},
        )
        assert dp.status_code == 200, dp.text
        assert dp.json()["studio_path"] == "/data/m8studio/projects/proj-dub/inbox/clip.mp4"
        tr = client.post("/v1/voice/dub/projects/dub-1/translate", json={"language": "en"})
        assert tr.status_code == 200, tr.text
        ex_dub = client.post(
            "/v1/voice/dub/projects/dub-1/export",
            json={"project_id": "proj-dub", "language": "en", "format": "mp4", "portaria_normalize": "off", "ephemeral": True},
        )
        assert ex_dub.status_code == 200, ex_dub.text
        assert "dub-1" in fake.deleted_dub_projects

        # 4. Captures & Personality
        caps = client.get("/v1/voice/captures").json()
        assert caps["total"] == 1
        prom = client.post("/v1/voice/captures/cap-1/promote-sample", json={"profile_id": "p-clone"})
        assert prom.status_code == 200
        comp = client.post("/v1/voice/personality/compose", json={"profile_id": "p-clone"})
        assert comp.status_code == 200
        rew = client.post("/v1/voice/personality/rewrite", json={"profile_id": "p-clone", "text": "Bora lá"})
        assert rew.status_code == 200 and rew.json()["text"].startswith("[persona]")


def test_transcribe_standalone_audio_routes_through_whisperx_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.startswith("/v1/gpu-session/") and request.method == "POST":
            return httpx.Response(200, json={"opened": True})
        if request.url.path.startswith("/v1/gpu-session/") and request.method == "DELETE":
            return httpx.Response(200, json={"worker_exited": True})
        if request.url.path == "/v1/transcribe" and request.method == "POST":
            return httpx.Response(200, json={"job_id": "wx-1"})
        if request.url.path == "/v1/jobs/wx-1" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "result": {
                        "text": "Olá do WhisperX",
                        "language": "pt",
                        "segments": [
                            {
                                "start": 0.0,
                                "end": 1.2,
                                "text": "Olá do WhisperX",
                                "words": [{"word": "Olá", "start": 0.0, "end": 0.3, "score": 0.99}],
                            }
                        ],
                    },
                },
            )
        if request.url.path == "/v1/jobs/wx-1" and request.method == "DELETE":
            return httpx.Response(200, json={"deleted": True})
        return httpx.Response(404, json={"detail": request.url.path})

    orig_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr("media8_engine.clients.httpx.AsyncClient", lambda *a, **kw: orig_client(*a, **{**kw, "transport": transport}))

    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        whisperx_url="http://whisperx:8770",
        whisperx_gpu_idle_sec=0.1,
    )
    with TestClient(create_app(cfg)) as client:
        r = client.post(
            "/v1/transcribe/audio",
            files={"file": ("clip.wav", _make_wav_bytes(), "audio/wav")},
            data={"language": "pt", "align": "true", "caller": "m8-voicebox-ui"},
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["engine"] == "m8-whisperx"
        assert data["text"] == "Olá do WhisperX"
        assert data["segments"][0]["words"][0]["word"] == "Olá"
        assert any(p == "/v1/transcribe" for _, p in calls)
        assert any(m == "DELETE" and p == "/v1/jobs/wx-1" for m, p in calls)


def test_gpu_lock_disconnect_while_waiting_leaves_zero_ghost_leases(tmp_path: Path) -> None:
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
    )
    app = create_app(cfg)

    async def scenario() -> None:
        # 1. Hold active hf-renderer lease so a standalone requester has to wait
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            r_hold = await client.post(
                "/v1/gpu-lock/acquire",
                json={"owner": "hf-1", "service": "hf-renderer", "operation": "render", "ttl_sec": 60, "timeout_sec": 5},
            )
            assert r_hold.status_code == 200
            hold_id = r_hold.json()["lease_id"]

            # 2. Simulate caller disconnecting mid-wait by cancelling the ASGI request task
            wait_task = asyncio.create_task(
                client.post(
                    "/v1/gpu-lock/acquire",
                    json={"owner": "m8-voicebox-ui", "service": "m8-voicebox", "operation": "tts:omnivoice", "ttl_sec": 90, "timeout_sec": 10},
                )
            )
            await asyncio.sleep(0.15)
            sched_busy = (await client.get("/v1/scheduler")).json()
            assert sched_busy["waiting"] == 1

            wait_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await wait_task
            await asyncio.sleep(0.05)

            # 3. Release hf-renderer -> queued voicebox waiter must ALREADY be gone (0 ghost leases)
            r_rel = await client.post("/v1/gpu-lock/release", json={"lease_id": hold_id})
            assert r_rel.status_code == 200
            sched_after = (await client.get("/v1/scheduler")).json()
            assert sched_after["waiting"] == 0
            assert sched_after["active"] == []

    asyncio.run(scenario())


def test_gpu_lock_disconnect_on_grant_boundary_releases_lease(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from starlette.requests import Request as StarletteRequest

    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
    )
    app = create_app(cfg)

    async def always_disconnected(self) -> bool:
        return True

    monkeypatch.setattr(StarletteRequest, "is_disconnected", always_disconnected)

    with TestClient(app) as client:
        r = client.post(
            "/v1/gpu-lock/acquire",
            json={"owner": "m8-voicebox-ui", "service": "m8-voicebox", "operation": "tts:omnivoice", "ttl_sec": 90, "timeout_sec": 5},
        )
        assert r.status_code == 499
        sched = client.get("/v1/scheduler").json()
        assert sched["active"] == []
        assert sched["waiting"] == 0


def test_gpu_lock_heartbeat_renews_standalone_and_protects_managed(tmp_path: Path) -> None:
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
    )
    app = create_app(cfg)

    with TestClient(app) as client:
        r_acq = client.post(
            "/v1/gpu-lock/acquire",
            json={"owner": "m8-voicebox-ui", "service": "m8-voicebox", "operation": "tts:omnivoice", "ttl_sec": 30, "timeout_sec": 5},
        )
        assert r_acq.status_code == 200
        lease = r_acq.json()
        first_exp = lease["expires_at"]

        r_hb = client.post(
            "/v1/gpu-lock/heartbeat",
            json={"lease_id": lease["lease_id"], "ttl_sec": 120},
        )
        assert r_hb.status_code == 200
        assert r_hb.json()["lease_id"] == lease["lease_id"]
        assert r_hb.json()["expires_at"] > first_exp + 60

        assert client.post("/v1/gpu-lock/release", json={"lease_id": lease["lease_id"]}).status_code == 200

    # Managed lease cannot be mutated/renewed via external heartbeat endpoint
    sched = ResourceScheduler(tmp_path / "state_managed")

    async def check_managed() -> None:
        async with sched.hold("hf-managed", "hf-renderer", "render", ttl_sec=60) as managed_lease:
            assert managed_lease.managed is True
            assert await sched.renew(managed_lease.lease_id, ttl_sec=120, allow_managed=False) is None

    asyncio.run(check_managed())


def test_standalone_lease_expiry_unblocks_waiting_hf_renderer(tmp_path: Path) -> None:
    sched = ResourceScheduler(tmp_path / "state_expiry", default_ttl_sec=1)

    async def scenario() -> None:
        # Acquire short-lived standalone lease (minimum 1s directly via scheduler)
        _lease = await sched.acquire("m8-voicebox-ui", "m8-voicebox", "tts:omnivoice", ttl_sec=1, managed=False)

        async def wait_hf() -> Any:
            return await sched.acquire("hf-1", "hf-renderer", "render", ttl_sec=60, timeout_sec=5.0, managed=True)

        hf_task = asyncio.create_task(wait_hf())
        await asyncio.sleep(0.1)
        assert (await sched.status())["waiting"] == 1

        # Wait up to 2.5s; lease expires at ~1.0s and must unblock hf-renderer automatically
        hf_lease = await asyncio.wait_for(hf_task, timeout=2.5)
        assert hf_lease.service == "hf-renderer"
        assert hf_lease.managed is True
        await sched.release(hf_lease.lease_id)

    asyncio.run(scenario())
