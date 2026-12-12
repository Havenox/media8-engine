"""Plan and verify the media variant before publishing anything to a project."""

from __future__ import annotations

import asyncio
import io
import json
import math
import re
from contextlib import nullcontext
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Literal

from PIL import Image, ImageCms, ImageOps, UnidentifiedImageError
from dotenv import dotenv_values
from fastapi import HTTPException

Normalize = Literal["auto", "off"]
RefResolution = Literal["720p", "1080p"]
AudioPolicy = Literal["role_based", "opus_all", "off"]
AUDIO_EXTENSIONS = {".wav", ".aiff", ".aif", ".pcm", ".mp3", ".m4a", ".aac", ".flac", ".opus", ".ogg", ".wma"}
RAW_PCM = ["-f", "s16le", "-sample_rate", "48000", "-ch_layout", "mono"]
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".gif", ".webp", ".avif", ".ico"}
VPX_DECODERS = {"vp8": "libvpx", "vp9": "libvpx-vp9"}
COLOR_KEYS = ("color_primaries", "color_transfer", "color_space", "color_range", "pix_fmt")
DEMUXERS = ("mov,matroska,webm,avi,mpeg,mpegts,flv,ogg,wav,mp3,aac,flac,aiff,asf,"
            "mxf,rm,ac3,eac3,amr,ape,au,wv,s16le")


class MediaError(Exception):
    pass


@dataclass
class Plan:
    profile: str
    action: str = "pass_through"
    suffix: str | None = None
    options: list[str] = field(default_factory=list)
    decoder: list[str] = field(default_factory=list)
    color_profile: dict = field(default_factory=dict)
    has_alpha: bool = False
    master_preserved: bool = False
    dimensions: tuple[int, int] | None = None
    duration: float = 0
    audio: bool = False
    source_start: float = 0
    audio_start: float | None = None
    pcm_check_codec: str = "pcm_s32le"
    audio_streams: int = 0


def policy(settings) -> tuple[str, AudioPolicy]:
    mode, opus = settings.media_portaria_mode, settings.media_portaria_audio_opus_enabled
    audio_policy = settings.media_portaria_audio_policy
    if settings.media_portaria_env_file is not None:
        try:
            with settings.media_portaria_env_file.open(encoding="utf-8-sig") as env:
                values = dotenv_values(stream=env, interpolate=False)
        except OSError:
            return "off", "off"
        mode = values.get("MEDIA_PORTARIA_MODE", mode)
        opus_value = values.get("MEDIA_PORTARIA_AUDIO_OPUS_ENABLED", str(opus))
        opus = str(opus_value).lower() in {"true", "1", "yes", "on"}
        audio_policy = values.get("MEDIA_PORTARIA_AUDIO_POLICY", audio_policy)
    if audio_policy is None:
        audio_policy = "opus_all" if opus else "off"
    return (mode if mode in {"active", "observe", "off"} else "off",
            audio_policy if audio_policy in {"role_based", "opus_all", "off"} else "off")


async def _run(*args: str, timeout: float = 7200) -> tuple[bytes, str]:
    child = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(child.communicate(), timeout)
    except (asyncio.CancelledError, TimeoutError):
        if child.returncode is None:
            child.kill()
        await child.communicate()
        raise
    diagnostic = stderr.decode("utf-8", "replace")
    if child.returncode:
        raise MediaError(diagnostic[-1800:] or f"{args[0]} exit {child.returncode}")
    return stdout, diagnostic


async def probe(path: Path) -> dict:
    raw, _ = await _run(
        "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", DEMUXERS,
        *(RAW_PCM if path.suffix.lower() == ".pcm" else []), "-show_streams", "-show_format",
        "-of", "json", str(path), timeout=45,
    )
    return json.loads(raw)


async def container_suffix(path: Path) -> str | None:
    try:
        data = await probe(path)
    except (MediaError, OSError, TimeoutError):
        return None
    container = data.get("format", {})
    formats = container.get("format_name", "").split(",")
    if "mov" in formats:
        return ".mov" if container.get("tags", {}).get("major_brand", "").strip() == "qt" else ".mp4"
    if "webm" in formats:
        with path.open("rb") as source:
            return ".webm" if b"webm" in source.read(4096) else ".mkv"
    return next(("." + fmt for fmt in formats if fmt in {"avi", "flv", "ogg", "wav", "mp3", "flac"}), None)


def vp_decoder(video: dict) -> list[str]:
    codec = VPX_DECODERS.get(video.get("codec_name"))
    return ["-c:v", codec] if codec and declares_alpha(video) else []


def declares_alpha(video: dict) -> bool:
    fmt = video.get("pix_fmt", "")
    return (str(video.get("tags", {}).get("alpha_mode")) == "1"
            or fmt.startswith(("yuva", "gbrap", "rgba", "bgra", "argb", "abgr", "ayuv", "ya8", "ya16")))


def _input(path: Path, decoder: list[str]) -> list[str]:
    return ["-protocol_whitelist", "file", "-format_whitelist", DEMUXERS, *decoder, "-i", str(path)]


async def _real_alpha(path: Path, decoder: list[str]) -> bool:
    # Stop at the first non-opaque frame. An opaque verdict requires decoding every frame.
    # Threshold in the original alpha depth before signalstats converts grayscale to YUV.
    frames, _ = await _run(
        "ffmpeg", "-v", "error", "-xerror", "-filter_threads", "1", *_input(path, decoder),
        "-map", "0:v:0", "-vf",
        "alphaextract,lut=y='if(lt(val,maxval),0,maxval)',format=gray,signalstats,"
        "metadata=select:key=lavfi.signalstats.YMIN:value=128:function=less,scale=2:2",
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-",
    )
    return bool(frames)


def _image_plan(path: Path) -> Plan | None:
    try:
        with Image.open(path) as image:
            if image.format not in {"PNG", "JPEG", "TIFF", "BMP", "GIF", "WEBP", "AVIF", "ICO", "JPEG2000"}:
                return None
            if getattr(image, "is_animated", False):
                return Plan("animated_image", master_preserved=True)
            alpha = "A" in image.getbands() or "transparency" in image.info
            if (image.format == "WEBP" and path.suffix.lower() == ".webp" and max(image.size) <= 2160
                    and image.getexif().get(274, 1) == 1 and not image.info.get("icc_profile")):
                image.load()
                return Plan("image", has_alpha=alpha)
            return Plan("image", "transcode", ".webp", has_alpha=alpha)
    except UnidentifiedImageError:
        return None


def _write_webp(source: Path, dest: Path, alpha: bool) -> None:
    with Image.open(source) as image:
        icc = image.info.get("icc_profile")
        image = ImageOps.exif_transpose(image)
        image.thumbnail((2160, 2160), Image.Resampling.LANCZOS)
        transparency = image.convert("RGBA").getchannel("A") if alpha else None
        color = image if image.mode in ("CMYK", "L", "RGB") else image.convert("RGB")
        if icc:
            color = ImageCms.profileToProfile(color, io.BytesIO(icc), ImageCms.createProfile("sRGB"), outputMode="RGB")
        else:
            color = color.convert("RGB")
        if transparency is not None:
            color.putalpha(transparency)
        color.save(dest, format="WEBP", lossless=alpha, quality=89, method=5, exact=alpha)
        with Image.open(dest) as result:
            result.load()
            if result.size != image.size or (alpha and result.getchannel("A").tobytes() != transparency.tobytes()):
                raise MediaError("WebP inválido ou com transparência divergente.")


def _dimensions(width: int, height: int, rotation: int, cap: int | None) -> tuple[int, int]:
    if round(rotation / 90) % 2:
        width, height = height, width
    scale = min(1, cap / min(width, height), math.sqrt(3840 * cap / (width * height))) if cap else 1
    return max(2, int(width * scale) & ~1), max(2, int(height * scale) & ~1)


def _faststart(path: Path) -> bool:
    with path.open("rb") as media:
        end = path.stat().st_size
        while media.tell() + 8 <= end:
            offset = media.tell()
            box = media.read(8)
            size = int.from_bytes(box[:4], "big")
            if box[4:] == b"moov":
                return True
            if box[4:] == b"mdat" or not size:
                return False
            header = 8
            if size == 1:
                size, header = int.from_bytes(media.read(8), "big"), 16
            if size < header or offset + size > end:
                return False
            media.seek(offset + size)
    return False


async def _cfr(path: Path) -> bool:
    _, errors = await _run(
        "ffmpeg", "-v", "info", "-xerror", *_input(path, []), "-map", "0:v:0", "-an",
        "-vf", "vfrdet", "-f", "null", "-",
    )
    match = re.search(r"VFR:[\d.]+\s*\((\d+)/(\d+)\)", errors)
    if match and int(match[1]) <= 1:
        return True
    # Fractional cadence in a coarse container time base can alternate adjacent ticks.
    deltas = re.search(r"min:\s*(\d+)\s+max:\s*(\d+)", errors)
    return bool(match and deltas and int(deltas[2]) - int(deltas[1]) <= 1)


def _protected_master(video: dict, container: dict) -> bool:
    tags = " ".join(str(value) for group in (video, container) for value in group.get("tags", {}).values())
    color = " ".join(video.get(key, "") for key in COLOR_KEYS[:3])
    pix = video.get("pix_fmt", "")
    side_data = str(video.get("side_data_list", [])).lower()
    return bool(re.search(r"smpte2084|arib-std-b67|bt2020|log", color, re.I)
                or re.search(r"\b(?:s-log\d?|slog\d?|logc\d?|v-log|n-log|canon log|c-log\d?)\b", tags, re.I)
                or re.search(r"(?:420|422|444|p)(?:9|10|12|14|16)(?:le|be)|422|p0[12]", pix)
                or str(video.get("bits_per_raw_sample", "")).isdigit() and int(video["bits_per_raw_sample"]) > 8
                or any(marker in side_data for marker in ("mastering display", "content light", "dovi")))


def _rate(value: str | None) -> Fraction:
    return Fraction(value) if value and value not in {"0/0", "N/A"} else Fraction(0)


def _seconds(value) -> float:
    return float(value) if value not in (None, "N/A") else 0.0


def _audio_plan(source: Path, role: str, container: dict, audio: list[dict], policy: AudioPolicy) -> Plan:
    if policy == "off":
        return Plan("audio")
    suffix = source.suffix.lower()
    formats = container.get("format_name", "").split(",")
    decoder = RAW_PCM if suffix == ".pcm" else []
    duration = _seconds(container.get("duration"))
    if policy == "opus_all" or role == "asset":
        opus = all(s["codec_name"] == "opus" and s.get("sample_rate") == "48000" for s in audio)
        compliant = suffix == ".opus" if policy == "opus_all" else suffix in {".ogg", ".opus"} and "ogg" in formats
        if opus and compliant:
            return Plan("audio_opus")
        return Plan("audio_opus", "transcode", ".opus" if policy == "opus_all" else ".ogg",
                    ["-map", "0:a", "-c:a", "libopus", "-ar", "48000", "-f", "ogg", *[
                        option for i, stream in enumerate(audio)
                        for option in (f"-b:a:{i}", "96k" if stream["channels"] == 1 else "128k",
                                       f"-mapping_family:a:{i}", "1" if stream["channels"] > 2 else "0")
                    ]], decoder=decoder, duration=duration, audio=True, audio_streams=len(audio))
    if all(s["codec_name"].startswith("pcm_") for s in audio):
        if len(audio) != 1 or audio[0]["channels"] > 8:
            return Plan("audio", master_preserved=True)
        stream = audio[0]
        check = "pcm_f64le" if stream["codec_name"].startswith("pcm_f") else "pcm_s32le"
        if stream.get("sample_rate") != "48000" and check == "pcm_s32le":
            check = "pcm_s24le"
        return Plan("audio_flac", "transcode", ".flac",
                    ["-map", "0:a", "-c:a", "flac", "-compression_level", "6", "-ar", "48000",
                     "-sample_fmt", "s32", "-bits_per_raw_sample", "24"],
                    decoder=decoder, duration=duration, audio=True, pcm_check_codec=check, audio_streams=1)
    return Plan("audio")


async def _plan(source: Path, role: str, resolution: RefResolution, audio_policy: AudioPolicy,
                allow_sdr_master_transcode: bool = False) -> Plan:
    if source.suffix.lower() == ".svg":
        return Plan("svg")
    image = await asyncio.to_thread(_image_plan, source)
    if image:
        return image
    try:
        metadata = await probe(source)
    except MediaError:
        if not source.suffix or source.suffix.lower() in IMAGE_EXTENSIONS | AUDIO_EXTENSIONS | {
            ".mov", ".mp4", ".m4v", ".webm", ".mkv", ".avi",
        }:
            raise
        return Plan(role)
    container = metadata.get("format", {})
    video = next((s for s in metadata["streams"] if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = [s for s in metadata["streams"] if s["codec_type"] == "audio"]
    if video is None:
        return _audio_plan(source, role, container, audio, audio_policy) if audio else Plan(role)

    codec = video["codec_name"]
    width, height = video["width"], video["height"]
    rotation = next((side["rotation"] for side in video.get("side_data_list", []) if "rotation" in side), 0)
    cap = int(resolution[:-1]) if role == "reference" else 1080 if role == "asset" else None
    dimensions = _dimensions(width, height, rotation, cap)
    duration = _seconds(container.get("duration")) or _seconds(video.get("duration"))
    decoder = vp_decoder(video)
    alpha = False
    ambiguous_alpha = False
    if declares_alpha(video):
        try:
            alpha = await _real_alpha(source, decoder)
        except MediaError:
            ambiguous_alpha = True
    protected = _protected_master(video, container)
    color = {key: video[key] for key in COLOR_KEYS if key in video}
    plan = Plan("alpha" if alpha else role, color_profile=color, has_alpha=alpha or ambiguous_alpha,
                dimensions=dimensions, duration=duration, audio=bool(audio), decoder=decoder,
                source_start=_seconds(video.get("start_time")),
                audio_start=_seconds(audio[0].get("start_time")) if audio else None)
    authorized_sdr = allow_sdr_master_transcode and role == "inbox" and all(
        video.get(key) == "bt709" for key in COLOR_KEYS[:3]
    ) and not _protected_master({**video, "pix_fmt": "", "bits_per_raw_sample": ""}, container)
    if ambiguous_alpha or (protected and not alpha and not authorized_sdr):
        plan.master_preserved = True
        return plan
    plan.options = ["-map", "0:v:0", "-map", "0:a?"]
    if dimensions != (width, height) or rotation:
        plan.options += ["-vf", f"scale={dimensions[0]}:{dimensions[1]}:flags=lanczos"]
    if alpha:
        if (codec == "vp9" and source.suffix.lower() == ".webm" and dimensions == (width, height) and not rotation
                and "webm" in container.get("format_name", "") and all(a["codec_name"] in {"opus", "vorbis"} for a in audio)):
            return plan
        plan.action, plan.suffix = "transcode", ".webm"
        plan.options += ["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-auto-alt-ref", "0",
                         "-row-mt", "1", "-threads", "4", "-crf", "20", "-b:v", "0", "-c:a", "libopus", "-ar", "48000"]
        return plan

    rate = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate")) or Fraction(30)
    nominal = _rate(video.get("r_frame_rate")) or rate
    bitrate = int(video.get("bit_rate") or container.get("bit_rate") or 0)
    target_bitrate = (8_000_000 if cap == 1080 else 4_000_000) if role == "reference" else max(
        3_000_000, int(width * height * float(rate) * 0.13)
    )
    mp4 = source.suffix.lower() == ".mp4" and "mp4" in container.get("format_name", "").split(",")
    good_audio = all(a["codec_name"] == "aac" and a.get("sample_rate") == "48000" for a in audio)
    conforming = (
        codec in ({"vp9", "h264"} if role == "reference" and mp4 else {"h264"})
        and video.get("pix_fmt") in {"yuv420p", "yuvj420p"}
        and dimensions == (width, height) and not rotation and 0 < bitrate <= target_bitrate
        and not declares_alpha(video)
        and (role != "reference" or nominal <= 30)
    )
    if conforming and await _cfr(source):
        if mp4 and good_audio and (_faststart(source) or role == "reference" and codec == "vp9"):
            return plan
        if codec == "h264":
            plan.action, plan.suffix = "remux", ".mp4"
            plan.options += ["-c:v", "copy", "-c:a", "copy" if good_audio else "aac"]
            if not good_audio:
                plan.options += ["-ar", "48000", "-b:a", "192k"]
            plan.options += ["-movflags", "+faststart"]
            return plan
    plan.action, plan.suffix = "transcode", ".mp4"
    matrix = f"scale={dimensions[0]}:{dimensions[1]}:flags=lanczos:in_color_matrix=auto:out_color_matrix=bt709"
    plan.options = ["-map", "0:v:0", "-map", "0:a?", "-vf", matrix]
    plan.options += ["-r", "30" if role == "reference" else str(nominal), "-fps_mode", "cfr",
                     "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_trc", "bt709",
                     "-color_primaries", "bt709", "-c:a", "aac", "-ar", "48000", "-b:a", "192k",
                     "-movflags", "+faststart"]
    if role == "asset":
        plan.options += ["-g", "30", "-bf", "0"]
    return plan


async def _validate_output(output: Path, plan: Plan) -> None:
    info = await probe(output)
    video = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    if plan.audio != bool(audio):
        raise MediaError("A presença de áudio mudou durante a Portaria.")
    if plan.dimensions and (not video or (video["width"], video["height"]) != plan.dimensions):
        raise MediaError("Dimensões de saída divergentes.")
    duration = _seconds(info["format"].get("duration"))
    if not duration or (plan.duration and abs(duration - plan.duration) > 0.15):
        raise MediaError("Duração de saída divergente.")
    if plan.audio_start is not None and video and audio:
        input_offset = plan.audio_start - plan.source_start
        output_offset = _seconds(audio.get("start_time")) - _seconds(video.get("start_time"))
        if abs(input_offset - output_offset) > 0.10:
            raise MediaError("Sincronia A/V divergente.")
    expected_video = {".mp4": "h264", ".webm": "vp9"}.get(plan.suffix)
    if expected_video and (not video or video["codec_name"] != expected_video):
        raise MediaError("Codec de vídeo de saída divergente.")
    expected_audio = {".ogg": "opus", ".opus": "opus", ".flac": "flac"}.get(plan.suffix)
    if expected_audio:
        tracks = [s for s in info["streams"] if s["codec_type"] == "audio"]
        if len(tracks) != plan.audio_streams or any(
            s["codec_name"] != expected_audio or s.get("sample_rate") != "48000" for s in tracks
        ):
            raise MediaError(f"Saída {expected_audio} inválida.")
    if plan.has_alpha and not await _real_alpha(output, vp_decoder(video or {})):
        raise MediaError("A saída perdeu a transparência.")
    await _run("ffmpeg", "-v", "error", "-xerror", *_input(output, vp_decoder(video or {})),
               "-map", "0:v?", "-map", "0:a?", "-f", "null", "-")


async def _pcm_hash(path: Path, decoder: list[str], codec: str) -> bytes:
    data, _ = await _run("ffmpeg", "-v", "error", "-xerror", *_input(path, decoder),
                         "-map", "0:a", "-ar", "48000", "-c:a", codec,
                         "-f", "streamhash", "-hash", "sha256", "-")
    return data


async def normalize_media(settings, scheduler, source: Path, role: str, normalize: Normalize,
                          resolution: RefResolution, cpu_pool, *, reserve_output,
                          mute_asset: bool = False, allow_sdr_master_transcode: bool = False,
                          policy_snapshot: tuple[str, AudioPolicy] | None = None) -> tuple[Path, dict]:
    mode, audio_policy = policy_snapshot or policy(settings)
    normalize_mode = "off" if normalize == "off" else mode
    facts = {"profile": role, "normalize_mode": normalize_mode, "ref_resolution": resolution,
             "encoder_used": None, "gpu_fallback_reason": None, "color_profile": {},
             "has_alpha": None, "master_preserved": False, "audio_policy": audio_policy,
             "audio_opus_enabled": audio_policy == "opus_all",
             "allow_sdr_master_transcode": allow_sdr_master_transcode}
    if normalize_mode == "off" or role in {"doc", "recipe"}:
        return source, {**facts, "action": "bypass" if normalize_mode == "off" else "pass_through"}
    try:
        async with cpu_pool:
            plan = await _plan(source, role, resolution, audio_policy, allow_sdr_master_transcode)
        facts.update(profile=plan.profile, color_profile=plan.color_profile, has_alpha=plan.has_alpha,
                     master_preserved=plan.master_preserved)
        if mute_asset and plan.audio and not plan.master_preserved and plan.profile in {"asset", "alpha"}:
            plan.audio, plan.audio_start = False, None
            if plan.action == "pass_through":
                plan.action, plan.suffix = "remux", source.suffix.lower()
                plan.options = ["-map", "0:v:0", "-c:v", "copy"]
                if plan.suffix == ".mp4":
                    plan.options += ["-movflags", "+faststart"]
            plan.options += ["-an"]
        if normalize_mode == "observe":
            return source, {**facts, "action": "pass_through", "planned_action": plan.action}
        facts["action"] = plan.action
        if plan.action == "pass_through":
            return source, facts
        output = source.with_name("variant" + plan.suffix)
        output_budget = max(64 * 1024 * 1024, source.stat().st_size * 2)
        reserve_output(output_budget)
        command = ["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-y", "-filter_threads", "2",
                   *_input(source, plan.decoder), *plan.options, "-fs", str(output_budget)]
        if plan.suffix == ".webp":
            async with cpu_pool:
                worker = asyncio.create_task(asyncio.to_thread(_write_webp, source, output, plan.has_alpha))
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    await asyncio.shield(worker)
                    raise
            facts["encoder_used"] = "libwebp"
            return output, facts
        if plan.suffix == ".mp4" and plan.action == "transcode":
            cq = "23" if role == "reference" else "19"
            reason = "nvenc_disabled" if not settings.media8_use_nvenc else "scheduler_unavailable"
            if settings.media8_use_nvenc and scheduler is not None:
                async with scheduler.hold("media8-engine", "media-portaria", "normalize", ttl_sec=7500):
                    try:
                        await _run(*command, "-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq",
                                   "-rc", "vbr", "-cq", cq, "-b:v", "0", str(output))
                        facts["encoder_used"] = "h264_nvenc"
                    except MediaError as exc:
                        if not re.search(r"nvenc|cuda|nvidia|no capable devices", str(exc), re.I):
                            raise
                        reason = str(exc).splitlines()[0][:240]
            if facts["encoder_used"] is None:
                async with cpu_pool:
                    await _run(*command, "-c:v", "libx264", "-preset", "veryfast", "-crf", cq,
                               "-threads", "4", str(output))
                facts.update(encoder_used="libx264", gpu_fallback_reason=reason)
        else:
            async with cpu_pool if plan.action == "transcode" else nullcontext():
                await _run(*command, str(output))
            facts["encoder_used"] = "copy" if plan.action == "remux" else (
                {".webm": "libvpx-vp9", ".flac": "flac"}.get(plan.suffix, "libopus")
            )
        async with cpu_pool:
            await _validate_output(output, plan)
            if plan.suffix == ".flac" and (
                await _pcm_hash(source, plan.decoder, plan.pcm_check_codec)
                != await _pcm_hash(output, [], plan.pcm_check_codec)
            ):
                return source, {**facts, "action": "pass_through", "master_preserved": True, "encoder_used": None}
        return output, facts
    except (MediaError, OSError, TimeoutError, ValueError, Image.DecompressionBombError, ImageCms.PyCMSError) as exc:
        raise HTTPException(422, f"Portaria de Mídia: {exc}") from exc
