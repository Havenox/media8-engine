"""Módulo asset-curator: manifest sha256 da inbox, slicer contínuo NVENC (5-12s) e contact sheet."""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from media8_engine.config import Settings

VIDEO_EXT = {".mov", ".mp4", ".m4v", ".mkv", ".webm"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".aac", ".flac"}

CUTOUT_PREFIXES = ("hf/", "assets/cutouts/", "cutouts/", "derived/cutouts/")
BROLL_PREFIXES = ("hf/", "assets/stock/", "assets/brolls/", "derived/brolls/", "brolls/", "stock/")


def normalize_asset_output_name(
    raw_name: str,
    *,
    strip_prefixes: tuple[str, ...],
    default_ext: str,
) -> str:
    """Normaliza nome de arquivo de saída removendo prefixos duplicados e bloqueando traversal."""
    s = str(raw_name or "").strip().replace("\\", "/").lstrip("/")
    while s.startswith("./"):
        s = s[2:]
    if not s:
        raise ValueError("output_name vazio.")
    if ":" in s or ".." in s.split("/"):
        raise ValueError(f"output_name inválido: {raw_name!r}")

    changed = True
    while changed:
        changed = False
        low = s.lower()
        for pref in strip_prefixes:
            if low.startswith(pref):
                s = s[len(pref) :].lstrip("/")
                changed = True
                break

    if not s or "/" in s or s.startswith("."):
        raise ValueError(
            f"output_name inválido ({raw_name!r}): informe apenas o nome do arquivo (ex.: hook{default_ext})."
        )
    ext = default_ext if default_ext.startswith(".") else f".{default_ext}"
    if not s.lower().endswith(ext.lower()):
        s = f"{s}{ext}"
    return s


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _ffprobe(path: Path) -> dict[str, Any]:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        return {}
    return json.loads(r.stdout or "{}")


def index_project_assets(settings: Settings, project_id: str, include_stock_cache: bool = True) -> dict[str, Any]:
    proj = settings.projects_dir / project_id
    inbox = proj / "inbox"
    brolls = proj / "derived" / "brolls"
    recipe = proj / "recipe"
    recipe.mkdir(parents=True, exist_ok=True)

    inbox_items: list[dict[str, Any]] = []
    derived_items: list[dict[str, Any]] = []
    library_items: list[dict[str, Any]] = []

    def _scan_file(fp: Path, base: Path, bucket: list[dict[str, Any]], compute_sha: bool = True) -> None:
        ext = fp.suffix.lower()
        kind = "video" if ext in VIDEO_EXT else ("image" if ext in IMAGE_EXT else ("audio" if ext in AUDIO_EXT else "other"))
        if kind == "other":
            return
        info = _ffprobe(fp) if kind in ("video", "audio") else {}
        vstream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
        dur = float(info.get("format", {}).get("duration") or vstream.get("duration") or 0.0)
        entry: dict[str, Any] = {
            "rel_path": fp.relative_to(base).as_posix(),
            "abs_path": str(fp),
            "kind": kind,
            "size_bytes": fp.stat().st_size,
            "duration": round(dur, 3) if dur else None,
            "width": vstream.get("width"),
            "height": vstream.get("height"),
        }
        if compute_sha:
            entry["sha256"] = _sha256(fp)
        bucket.append(entry)

    if inbox.is_dir():
        for p in sorted(inbox.rglob("*")):
            if p.is_file() and not p.name.startswith("."):
                _scan_file(p, inbox, inbox_items, compute_sha=True)
    if brolls.is_dir():
        for p in sorted(brolls.rglob("*")):
            if p.is_file() and not p.name.startswith("."):
                _scan_file(p, brolls, derived_items, compute_sha=False)
    if include_stock_cache and (settings.library_dir / "stock-cache").is_dir():
        sc = settings.library_dir / "stock-cache"
        for p in sorted(sc.rglob("*")):
            if p.is_file() and not p.name.startswith("."):
                _scan_file(p, sc, library_items, compute_sha=False)

    (recipe / "inbox_manifest.json").write_text(
        json.dumps({"project_id": project_id, "updated_at": time.time(), "files": inbox_items}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    catalog = {
        "project_id": project_id,
        "inbox": inbox_items,
        "derived_brolls": derived_items,
        "library_stock": library_items,
    }
    (recipe / "assets_catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    return catalog


def build_contact_sheet(
    settings: Settings,
    project_id: str,
    *,
    cols: int = 4,
    thumb_w: int = 360,
    thumb_h: int = 360,
) -> dict[str, Any]:
    """Gera 1 contact sheet compacta de todos os materiais visuais (vídeos no meio + fotos)."""
    proj = settings.projects_dir / project_id
    catalog = index_project_assets(settings, project_id, include_stock_cache=True)
    visuals = [
        ("inbox", Path(x["abs_path"]), x) for x in catalog["inbox"] if x["kind"] in ("video", "image")
    ] + [
        ("broll", Path(x["abs_path"]), x) for x in catalog["derived_brolls"] if x["kind"] in ("video", "image")
    ] + [
        ("stock", Path(x["abs_path"]), x) for x in catalog["library_stock"] if x["kind"] in ("video", "image")
    ]

    if not visuals:
        raise FileNotFoundError(f"Nenhum asset visual encontrado em {project_id}")

    out_path = proj / "derived" / "contact_sheet.jpg"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = math.ceil(len(visuals) / cols)
    pad = 14
    cell_h = thumb_h + 36
    canvas = Image.new("RGB", (cols * thumb_w + (cols + 1) * pad, rows * cell_h + (rows + 1) * pad), (18, 20, 24))
    draw = ImageDraw.Draw(canvas)

    with tempfile.TemporaryDirectory(prefix="m8sheet-") as tmp:
        tmp_dir = Path(tmp)
        for idx, (tag, fp, meta) in enumerate(visuals):
            img_path = fp
            if meta["kind"] == "video":
                t = max(0.2, float(meta.get("duration") or 1.0) * 0.35)
                img_path = tmp_dir / f"v_{idx:03d}.jpg"
                subprocess.run(
                    ["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", str(fp), "-frames:v", "1", "-q:v", "3", str(img_path)],
                    capture_output=True,
                )
            try:
                im = Image.open(img_path).convert("RGB")
                im.thumbnail((thumb_w, thumb_h), Image.Resampling.LANCZOS)
            except Exception:
                im = Image.new("RGB", (thumb_w, thumb_h), (40, 40, 45))

            col_i, row_i = idx % cols, idx // cols
            x0 = pad + col_i * (thumb_w + pad)
            y0 = pad + row_i * (cell_h + pad)
            ox = x0 + (thumb_w - im.width) // 2
            oy = y0 + (thumb_h - im.height) // 2
            canvas.paste(im, (ox, oy))
            dur_lbl = f" ({meta['duration']:.1f}s)" if meta.get("duration") else ""
            label = f"[{idx + 1}] {tag}: {fp.name[:28]}{dur_lbl}"
            draw.text((x0 + 4, y0 + thumb_h + 8), label, fill=(235, 235, 235))

    canvas.save(out_path, "JPEG", quality=88)
    return {
        "project_id": project_id,
        "contact_sheet": str(out_path),
        "items_count": len(visuals),
        "items": [{"index": i + 1, "source": t, "name": fp.name, "rel_path": m["rel_path"], "duration": m.get("duration")}
                  for i, (t, fp, m) in enumerate(visuals)],
    }


def encode_broll_gop12(
    settings: Settings,
    *,
    source_path: Path,
    dest_path: Path,
    width: int = 1080,
    fps: int = 30,
    start: float | None = None,
    duration: float | None = None,
) -> None:
    """Codifica clip de B-roll mudo em MP4 H.264/yuv420p com -g 12 (NVENC + fallback CPU)."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    trim_args: list[str] = []
    if start is not None:
        trim_args.extend(["-ss", f"{max(0.0, start):.3f}"])
    in_args = [*trim_args, "-i", str(source_path)]
    if duration is not None:
        in_args.extend(["-t", f"{duration:.3f}"])

    vf = f"scale='min({width},iw)':-2:flags=lanczos,fps={fps}"
    common_tail = ["-an", "-vf", vf]
    enc_nvenc = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "18", "-g", "12", "-bf", "2", "-pix_fmt", "yuv420p"]
    enc_cpu = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-g", "12", "-pix_fmt", "yuv420p"]

    def _run(enc: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["ffmpeg", "-v", "error", "-y", *in_args, *common_tail, *enc, "-movflags", "+faststart", str(dest_path)],
            capture_output=True,
            text=True,
        )

    if settings.media8_use_nvenc:
        proc = _run(enc_nvenc)
        if proc.returncode == 0:
            return
    proc_cpu = _run(enc_cpu)
    if proc_cpu.returncode != 0:
        raise RuntimeError(f"FFmpeg falhou preparando B-roll: {proc_cpu.stderr[-1000:]}")


def prepare_broll_asset(
    settings: Settings,
    project_id: str,
    *,
    source_path: Path,
    output_name: str,
    width: int = 1080,
    fps: int = 30,
    reencode_gop12: bool = True,
) -> dict[str, Any]:
    """Salva um B-roll inteiro em derived/brolls/ (e copia para hf/assets/stock/) pronto p/ hf-renderer."""
    proj = settings.projects_dir / project_id
    out_dir = proj / "derived" / "brolls"
    hf_stock = proj / "hf" / "assets" / "stock"
    out_dir.mkdir(parents=True, exist_ok=True)
    hf_stock.mkdir(parents=True, exist_ok=True)

    safe_name = normalize_asset_output_name(output_name, strip_prefixes=BROLL_PREFIXES, default_ext=".mp4")
    dst = out_dir / safe_name
    hf_dst = hf_stock / safe_name

    if reencode_gop12:
        encode_broll_gop12(settings, source_path=source_path, dest_path=dst, width=width, fps=fps)
    else:
        shutil.copy2(source_path, dst)

    shutil.copy2(dst, hf_dst)
    return {
        "project_id": project_id,
        "broll": str(dst),
        "rel_path": f"derived/brolls/{safe_name}",
        "hf_asset": f"assets/stock/{safe_name}",
        "size_mb": round(dst.stat().st_size / (1024 * 1024), 2),
    }


def slice_continuous_broll(
    settings: Settings,
    project_id: str,
    *,
    source_path: Path,
    start: float,
    duration: float,
    output_name: str,
    width: int | None = None,
    fps: float | None = None,
) -> dict[str, Any]:
    from .recipe import resolve_project
    effective = resolve_project(settings, project_id)["effective"]
    limits = effective.get("broll", {})
    if duration <= 0 or (limits.get("enabled") and not limits["min_s"] <= duration <= limits["max_s"]):
        raise ValueError("Duração de B-roll fora do intervalo da receita.")
    if width is None:
        width = effective["canvas"]["width"]
    if fps is None:
        fps = effective["canvas"]["fps"]
    proj = settings.projects_dir / project_id
    out_dir = proj / "derived" / "brolls"
    hf_stock = proj / "hf" / "assets" / "stock"
    out_dir.mkdir(parents=True, exist_ok=True)
    hf_stock.mkdir(parents=True, exist_ok=True)

    safe_name = normalize_asset_output_name(output_name, strip_prefixes=BROLL_PREFIXES, default_ext=".mp4")
    dst = out_dir / safe_name
    hf_dst = hf_stock / safe_name

    encode_broll_gop12(
        settings,
        source_path=source_path,
        dest_path=dst,
        width=width,
        fps=fps,
        start=start,
        duration=duration,
    )
    shutil.copy2(dst, hf_dst)
    return {
        "project_id": project_id,
        "broll": str(dst),
        "hf_asset": f"assets/stock/{safe_name}",
        "duration": duration,
        "size_mb": round(dst.stat().st_size / (1024 * 1024), 2),
    }
