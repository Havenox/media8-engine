import hashlib
import subprocess

import pytest
from fastapi.testclient import TestClient

from media8_engine import storage_manager
from media8_engine.api import create_app
from test_media_portaria import config, ffmpeg, preflight, raw
from test_storage_s3 import FakeS3Client


def pcm(path):
    return subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0",
        "-c:a", "pcm_s32le", "-f", "hash", "-hash", "sha256", "-",
    ])


@pytest.mark.parametrize("ext,codec", [("wav", "pcm_s24le"), ("aiff", "pcm_s16be"), ("pcm", "pcm_s16le")])
def test_analytical_pcm_and_off_hot_reload(tmp_path, ext, codec):
    env = tmp_path / ".env"
    env.write_text("MEDIA_PORTARIA_MODE=active\nMEDIA_PORTARIA_AUDIO_POLICY=role_based\n")
    cfg = config(tmp_path, media_portaria_env_file=env, media_portaria_audio_opus_enabled=True)
    source = tmp_path / f"voice.{ext}"
    args = ["-f", "s16le"] if ext == "pcm" else []
    ffmpeg("-f", "lavfi", "-i", "sine=sample_rate=48000:duration=1", "-c:a", codec, *args, source)
    payload = source.read_bytes()
    project = cfg.projects_dir / "portaria"
    with TestClient(create_app(cfg)) as client:
        assert client.get("/health").json()["media_portaria"]["audio_policy"] == "role_based"
        for role, target in [("inbox", "inbox"), ("reference", "references")]:
            result = raw(client, source.name, payload, target=target)
            assert result.status_code == 200, result.text
            info = result.json()
            assert info["action"] == "transcode" and info["stored_path"].endswith(".flac")
            assert info["original_sha256"] == hashlib.sha256(payload).hexdigest()
            if ext != "pcm":
                assert pcm(project / info["stored_path"]) == pcm(source)
            assert preflight(client, source.name, payload, role=role).json()["stored_path"] == info["stored_path"]
            assert client.get("/v1/projects/portaria/download", params={
                "path": info["stored_path"],
            }).headers["content-type"] == "audio/flac"
        env.write_text("MEDIA_PORTARIA_MODE=observe\nMEDIA_PORTARIA_AUDIO_POLICY=role_based\n")
        obs = raw(client, source.name, payload).json()
        assert obs["planned_action"] == "transcode" and obs["stored_sha256"] == obs["original_sha256"]
        env.write_text("MEDIA_PORTARIA_MODE=active\nMEDIA_PORTARIA_AUDIO_POLICY=off\n")
        assert client.get("/health").json()["media_portaria"]["audio_policy"] == "off"
        assert raw(client, source.name, payload).json()["stored_path"] == f"inbox/{source.name}"
        bypass = raw(client, f"bypass.{ext}", payload, normalize="off").json()
        assert bypass["action"] == "bypass" and bypass["stored_sha256"] == bypass["original_sha256"]


def test_audio_assets_lossy_source_and_warm(tmp_path, monkeypatch):
    cfg = config(tmp_path, media_portaria_audio_policy="role_based", storage_backend="s3",
                 s3_endpoint="http://unused", s3_access_key="scratch", s3_secret_key="scratch")
    s3 = FakeS3Client()
    monkeypatch.setattr(storage_manager, "_create_s3_client", lambda _: s3)
    wav = tmp_path / "voice.wav"
    mp3 = tmp_path / "music.mp3"
    ffmpeg("-f", "lavfi", "-i", "sine=sample_rate=48000:duration=2", wav)
    ffmpeg("-i", wav, "-c:a", "libmp3lame", "-b:a", "320k", mp3)
    with TestClient(create_app(cfg)) as client:
        speech = raw(client, wav.name, wav.read_bytes()).json()
        for name in (wav, mp3):
            media = raw(client, name.name, name.read_bytes(), target="hf_assets")
            assert media.status_code == 200, media.text
            track = media.json()
            assert track["action"] == "transcode" and track["stored_path"].endswith(".ogg")
            path = cfg.projects_dir / "portaria" / track["stored_path"]
            copy = raw(client, "compliant-" + path.name, path.read_bytes(), target="hf_assets").json()
            assert copy["action"] == "pass_through"
            assert copy["original_sha256"] == copy["stored_sha256"]
        lossy = raw(client, mp3.name, mp3.read_bytes()).json()
        assert lossy["stored_path"] == "inbox/music.mp3" and lossy["action"] == "pass_through"
        assert lossy["original_sha256"] == lossy["stored_sha256"]
        source = cfg.projects_dir / "portaria" / speech["stored_path"]
        copy = raw(client, "compliant.flac", source.read_bytes()).json()
        assert copy["action"] == "pass_through"
        storage_manager.transition_tier(cfg, "portaria", "WARM", s3_client=s3)
        storage_manager.transition_tier(cfg, "portaria", "HOT", s3_client=s3)
        for name, role, original in [(wav, "inbox", speech), (mp3, "asset", track)]:
            assert preflight(client, name.name, name.read_bytes(), role=role).json()["stored_path"] == original["stored_path"]


def test_flac_resamples_integer_pcm_and_preserves_unrepresentable_float(tmp_path):
    cfg = config(tmp_path, media_portaria_audio_policy="role_based")
    base = tmp_path / "native.wav"
    precise = tmp_path / "precise.wav"
    ffmpeg("-f", "lavfi", "-i", "sine=sample_rate=44100:duration=0.5", base)
    ffmpeg("-f", "lavfi", "-i", "aevalsrc=0.1234567*sin(2*PI*440*t):s=48000:d=0.5",
           "-c:a", "pcm_f32le", precise)
    with TestClient(create_app(cfg)) as client:
        converted = raw(client, base.name, base.read_bytes()).json()
        assert converted["stored_path"] == "inbox/native.flac" and converted["action"] == "transcode"
        preserved = raw(client, precise.name, precise.read_bytes()).json()
        assert preserved["master_preserved"] and preserved["action"] == "pass_through"
        assert preserved["stored_sha256"] == preserved["original_sha256"]
