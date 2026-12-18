"""Testes de extração determinística de voice-envelope.json (Plano 025.C)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from media8_engine import edit_events
from media8_engine.api import create_app
from media8_engine.config import Settings


def _cfg(tmp_path: Path, **overrides) -> Settings:
    return Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        storage_backend="local-ssd",
        api_key="test-key",
        vendor_helpers_dir=Path("/app/vendor_helpers"),
        **overrides,
    )


def _make_speech_fixture(wav_path: Path) -> None:
    # 0.0-0.6s silêncio, 0.6-1.4s tom 320Hz (fala simulada), 1.4-2.0s silêncio
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=48000:cl=mono:d=0.6",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=320:sample_rate=48000:duration=0.8",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=48000:cl=mono:d=0.6",
        "-filter_complex",
        "[0:a][1:a][2:a]concat=n=3:v=0:a=1[out]",
        "-map",
        "[out]",
        str(wav_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def test_voice_envelope_extraction_cache_rest_and_kill_switch(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    proj = cfg.projects_dir / "env-demo"
    narration = proj / "inbox" / "voz.wav"
    _make_speech_fixture(narration)

    env1 = edit_events.extract_voice_envelope(
        proj, {"narration_source": "inbox/voz.wav"}, 2.0, 30.0
    )
    assert env1["extractor"] == edit_events.VOICE_ENVELOPE_EXTRACTOR
    assert env1["fps"] == 30.0
    assert env1["frame_count"] >= 60
    assert max(env1["rms"][0:10]) < 0.05
    assert max(env1["rms"][20:38]) > 0.7
    assert max(env1["rms"][48:59]) < 0.05
    assert len(env1["speech_spans"]) == 1
    assert 0.5 <= env1["speech_spans"][0][0] <= 0.65
    assert 1.3 <= env1["speech_spans"][0][1] <= 1.5

    # Cache hit determinístico por SHA-256
    env2 = edit_events.extract_voice_envelope(
        proj, {"narration_source": "inbox/voz.wav"}, 2.0, 30.0
    )
    assert env2 == env1

    # REST GET /v1/projects/{project_id}/voice-envelope
    with TestClient(create_app(cfg)) as client:
        r = client.get("/v1/projects/env-demo/voice-envelope", headers={"X-API-Key": "test-key"})
        assert r.status_code == 200
        assert r.json()["source_sha256"] == env1["source_sha256"]

    # Kill-switch
    with pytest.raises(ValueError, match="VOICE_ENVELOPE_ENABLED=false"):
        edit_events.extract_voice_envelope(
            proj, {"narration_source": "inbox/voz.wav"}, 2.0, 30.0, enabled=False
        )
    cfg_off = _cfg(tmp_path, voice_envelope_enabled=False)
    with TestClient(create_app(cfg_off)) as client_off:
        r_off = client_off.get("/v1/projects/env-demo/voice-envelope", headers={"X-API-Key": "test-key"})
        assert r_off.status_code == 503
        assert r_off.json()["detail"]["code"] == "voice_envelope_disabled"
