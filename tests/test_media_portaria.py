import asyncio
import hashlib
import io
import subprocess

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from media8_engine import media_portaria, scene_builder, storage_manager, transfer
from media8_engine.api import create_app
from media8_engine.config import Settings
from media8_engine.scheduler import ResourceScheduler
from media8_engine.storage_guard import StorageConflict
from test_storage_s3 import FakeS3Client


def config(tmp_path, **extra):
    return Settings(
        m8_studio_data=tmp_path / "studio", state_dir=tmp_path / "state", jobs_dir=tmp_path / "jobs",
        ingest_tmp_dir=tmp_path / "ingest", api_key="", media8_use_nvenc=False,
        media_portaria_mode="active", media_portaria_min_free_mb=0, **extra,
    )


def image_bytes(mode="RGB", size=(32, 16), format="PNG", **options):
    storage = io.BytesIO()
    Image.new(mode, size, (24, 128, 58, 99) if mode == "RGBA" else (24, 128, 58)).save(
        storage, format=format, **options
    )
    return storage.getvalue()


def raw(client, name, payload, **params):
    return client.post("/v1/projects/portaria/upload-raw", params={"filename": name, **params}, content=payload)


def preflight(client, name, payload, role="asset", **opts):
    return client.post("/v1/projects/portaria/media/preflight", json={
        "role": role, "filename": name, "size_bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
        **opts,
    })


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-filter_threads", "2", *map(str, args)],
                   capture_output=True, check=True)


def test_image_profiles_preflight_and_conflict(tmp_path):
    cfg = config(tmp_path)
    logo = image_bytes("RGBA")
    big = image_bytes(size=(3840, 2160))
    exif = Image.Exif()
    exif[274] = 6
    portrait = image_bytes(format="JPEG", exif=exif)
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="3"/>'
    project = cfg.projects_dir / "portaria"
    with TestClient(create_app(cfg)) as client:
        for name, data, out, action in (
            ("logo.png", logo, "logo.webp", "transcode"), ("generated.png", big, "generated.webp", "transcode"),
            ("portrait.jpg", portrait, "portrait.webp", "transcode"), ("vector.svg", svg, "vector.svg", "pass_through"),
        ):
            res = raw(client, name, data, target="hf_assets")
            assert res.status_code == 200, res.text
            receipt = res.json()
            assert (receipt["stored_path"], receipt["action"]) == ("hf/assets/" + out, action)
            assert receipt["original_sha256"] == hashlib.sha256(data).hexdigest()
            assert preflight(client, name, data).json()["stored_path"] == receipt["stored_path"]
            assert preflight(client, out, data).json()["status"] == "reused"
        assets = project / "hf" / "assets"
        assert (assets / "vector.svg").read_bytes() == svg
        assert not (assets / "logo.png").exists()
        with Image.open(assets / "logo.webp") as output:
            assert output.getchannel("A").getextrema() == (99, 99)
        with Image.open(assets / "generated.webp") as output:
            assert output.size == (2160, 1215)
        with Image.open(assets / "portrait.webp") as output:
            assert output.size == (16, 32) and output.getexif().get(274) is None
        conflict = raw(client, "logo.jpg", portrait, target="hf_assets")
        assert conflict.status_code == 409, conflict.text
        assert raw(client, "logo.jpg", portrait, target="hf_assets", overwrite=True).status_code == 200
        assert preflight(client, "logo.png", logo).json()["status"] == "upload_required"
        assert not list((cfg.m8_studio_data / ".media-portaria").glob("*/.active"))


def test_live_observe_off_and_raw_do_not_reuse_normalized_variant(tmp_path):
    env = tmp_path / ".env"
    env.write_text("MEDIA_PORTARIA_MODE=active\n")
    cfg = config(tmp_path, media_portaria_env_file=env)
    payload = image_bytes("RGBA")
    with TestClient(create_app(cfg)) as client:
        assert raw(client, "photo.png", payload, target="hf_assets").json()["action"] == "transcode"
        assert preflight(client, "photo.png", payload, normalize="off").json()["status"] == "upload_required"
        bypass = raw(client, "raw.png", payload, target="hf_assets", normalize="off").json()
        assert (bypass["stored_path"], bypass["action"]) == ("hf/assets/raw.png", "bypass")
        assert bypass["original_sha256"] == bypass["stored_sha256"]
        env.write_text("MEDIA_PORTARIA_MODE=observe\n")
        observed = raw(client, "observe.png", payload, target="hf_assets").json()
        assert observed["planned_action"] == "transcode" and observed["action"] == "pass_through"
        assert observed["original_sha256"] == observed["stored_sha256"]
        env.write_text("MEDIA_PORTARIA_MODE=off\n")
        off = raw(client, "another.png", image_bytes(size=(44, 22)), target="hf_assets").json()
        assert off["action"] == "bypass"


def test_prores_master_consent_hdr_and_normalized_destination_conflict(tmp_path):
    master, hdr = tmp_path / "camera.mov", tmp_path / "hdr.mov"
    base = ("-f", "lavfi", "-i", "testsrc2=size=160x96:rate=24:duration=1",
            "-c:v", "prores_ks", "-threads", "2", "-pix_fmt", "yuv422p10le", "-movflags", "+write_colr")
    ffmpeg(*base, "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709",
           "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", master)
    ffmpeg(*base, "-vf", "setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc",
           "-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-colorspace", "bt2020nc", hdr)
    cfg = config(tmp_path)
    payload = master.read_bytes()
    with TestClient(create_app(cfg)) as client:
        default = raw(client, master.name, payload).json()
        assert default["master_preserved"] and default["stored_path"] == "inbox/camera.mov"
        protected = raw(client, hdr.name, hdr.read_bytes(), allow_sdr_master_transcode=True).json()
        assert protected["master_preserved"] and protected["color_profile"]["color_transfer"] == "arib-std-b67"
        assert raw(client, "camera.mp4", b"existing", normalize="off").status_code == 200
        result = raw(client, master.name, payload, allow_sdr_master_transcode=True)
        assert result.status_code == 409, result.text
        result = raw(client, master.name, payload, allow_sdr_master_transcode=True, overwrite=True)
        assert result.status_code == 200, result.text
        normalized = result.json()
        assert normalized["stored_path"] == "inbox/camera.mp4"
        assert normalized["action"] == "transcode"
        assert normalized["encoder_used"] == "libx264"
        assert normalized["bytes_saved"] > 0
        assert preflight(client, master.name, payload, role="inbox",
                         allow_sdr_master_transcode=True).json()["stored_path"] == "inbox/camera.mp4"


def test_real_alpha_opacity_and_scene_checkpoint(tmp_path):
    alpha = tmp_path / "alpha.mov"
    opaque = tmp_path / "opaque.webm"
    ffmpeg("-f", "lavfi", "-i",
           "nullsrc=size=160x96:rate=12,format=yuva444p10le,geq=lum=400:cb=512:cr=512:a='if(lt(X,30),0,1023)'",
           "-t", "1", "-c:v", "prores_ks", "-profile:v", "4", "-threads", "2", alpha)
    ffmpeg("-f", "lavfi", "-i",
           "nullsrc=size=160x96:rate=12,format=yuva420p,geq=lum=100:cb=128:cr=128:a=255",
           "-t", "0.5", "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-auto-alt-ref", "0", opaque)
    cfg = config(tmp_path)
    with TestClient(create_app(cfg)) as client:
        result = raw(client, alpha.name, alpha.read_bytes(), target="hf_assets")
        assert result.status_code == 200, result.text
        assert result.json()["stored_path"] == "hf/assets/alpha.webm"
        assert result.json()["has_alpha"]
        assert not raw(client, opaque.name, opaque.read_bytes()).json()["has_alpha"]
    project = cfg.projects_dir / "portaria"
    frame = scene_builder._extract_last_frame(project / "hf/assets/alpha.webm", project / "hf")
    assert frame
    with Image.open(project / "hf" / frame) as output:
        assert output.mode == "RGBA" and output.getchannel("A").getextrema() == (0, 255)


def test_opus_flag_and_warm_reuse(tmp_path, monkeypatch):
    cfg = config(tmp_path, media_portaria_audio_opus_enabled=True, storage_backend="s3",
                 s3_endpoint="http://unused", s3_access_key="test", s3_secret_key="synthetic")
    s3 = FakeS3Client()
    monkeypatch.setattr(storage_manager, "_create_s3_client", lambda _: s3)
    wav = tmp_path / "voice.wav"
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=400:sample_rate=48000:duration=2", wav)
    payload = wav.read_bytes()
    with TestClient(create_app(cfg)) as client:
        result = raw(client, wav.name, payload, target="hf_assets")
        assert result.status_code == 200, result.text
        receipt = result.json()
        assert receipt["stored_path"] == "hf/assets/voice.opus" and receipt["bytes_saved"] > 0
        assert client.get("/v1/projects/portaria/download", params={"path": receipt["stored_path"]}).headers[
            "content-type"
        ].startswith("audio/ogg")
        storage_manager.transition_tier(cfg, "portaria", "WARM", s3_client=s3)
        storage_manager.transition_tier(cfg, "portaria", "HOT", s3_client=s3)
        assert preflight(client, wav.name, payload).json()["stored_sha256"] == receipt["stored_sha256"]


def test_portaria_nvenc_yields_to_render_waiting_and_active(tmp_path):
    async def scenario():
        scheduler = ResourceScheduler(tmp_path, max_render_hf=1)
        blocker = await scheduler.acquire("fixture", "background-remover", "prepare")
        portaria = asyncio.create_task(scheduler.acquire("fixture", "media-portaria", "normalize"))
        await asyncio.sleep(0)
        renderer = asyncio.create_task(scheduler.acquire("fixture", "hf-renderer", "render"))
        await asyncio.sleep(0)
        assert not portaria.done() and not renderer.done()
        await scheduler.release(blocker.lease_id)
        render_lease = await asyncio.wait_for(renderer, 2)
        assert not portaria.done()
        await scheduler.release(render_lease.lease_id)
        lease = await asyncio.wait_for(portaria, 2)
        assert lease.pool == "portaria_nvenc"
        await scheduler.release(lease.lease_id)
    asyncio.run(scenario())


def test_publication_revalidates_hot_and_discards_stage(tmp_path, monkeypatch):
    cfg = config(tmp_path, storage_backend="s3", s3_endpoint="http://unused",
                 s3_access_key="test", s3_secret_key="synthetic")
    s3 = FakeS3Client()
    monkeypatch.setattr(storage_manager, "_create_s3_client", lambda _: s3)
    project = transfer.ensure_project_hot_for_write(cfg, "portaria").resolve()
    dest = project / "inbox" / "new.png"

    async def upload():
        async def stream():
            yield image_bytes()

        return await transfer._write_stream_atomic(
            settings=cfg, proj=project, dest=dest, target="inbox", project_id="portaria",
            chunks=stream(), overwrite=False, expected_sha256=None,
        )

    async def scenario():
        entered = asyncio.Event()
        resume = asyncio.Event()
        original = media_portaria.normalize_media

        async def delayed(*args, **kwargs):
            entered.set()
            await resume.wait()
            return await original(*args, **kwargs)

        monkeypatch.setattr(media_portaria, "normalize_media", delayed)
        pending = asyncio.create_task(upload())
        await asyncio.wait_for(entered.wait(), 3)
        await asyncio.to_thread(storage_manager.transition_tier, cfg, "portaria", "WARM", s3_client=s3)
        resume.set()
        with pytest.raises(StorageConflict):
            await pending

        assert not project.exists()
        assert not list((cfg.m8_studio_data / ".media-portaria").glob("*/.active"))

    asyncio.run(scenario())


def test_disk_guard_rejects_before_project_publication(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    free = 1024

    def guard(directory, required):
        if required > free:
            raise HTTPException(507, "Capacidade de staging insuficiente")

    monkeypatch.setattr(transfer.media_staging, "check_space", guard)
    with TestClient(create_app(cfg)) as client:
        res = raw(client, "logo.png", image_bytes(), target="hf_assets")
        assert res.status_code == 507, res.text
        assert not (cfg.projects_dir / "portaria" / "hf/assets/logo.webp").exists()
        assert not list((cfg.m8_studio_data / ".media-portaria").glob("*/.active"))
