"""GPU-first H.264 encoding for Media8 intermediates."""
import asyncio
import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def encode_h264(settings, args: list[str], destination: Path, *, gop: int | None = None) -> str:
    command = ["ffmpeg", "-v", "error", "-nostdin", "-y", *args]
    tail = ["-pix_fmt", "yuv420p", "-movflags", "+faststart", str(destination)]
    if gop:
        tail[:0] = ["-g", str(gop)]
    if settings.media8_use_nvenc:
        encoder = "h264_nvenc"
        result = subprocess.run(
            [*command, "-c:v", encoder, "-preset", "p4", "-rc", "vbr", "-cq", "18",
             "-b:v", "0", "-bf", "2", *tail],
            capture_output=True, text=True,
        )
        if result.returncode == 0:
            logger.info("encoder_used=%s", encoder)
            return encoder
        reason = f"nvenc_exit_{result.returncode}"
    else:
        reason = "disabled_by_configuration"
    encoder = "libx264"
    logger.warning("encoder_used=%s gpu_fallback_reason=%s", encoder, reason)
    result = subprocess.run(
        [*command, "-c:v", encoder, "-preset", "veryfast", "-crf", "18", "-threads", "2", *tail],
        capture_output=True, text=True,
    )
    if result.returncode:
        raise RuntimeError(f"FFmpeg falhou ao codificar H.264: {result.stderr[-1000:]}")
    return encoder


async def cutout_window(settings, scheduler, source: Path, destination: Path, start: float, duration: float) -> None:
    args = ["-ss", f"{start:.3f}", "-i", str(source), "-t", f"{duration:.3f}", "-an"]
    async with scheduler.hold("media8-engine", "nvenc-fast", "cutout-window"):
        await asyncio.to_thread(encode_h264, settings, args, destination)
