"""Módulo de transferência LAN segura: streaming upload com SHA-256, listagem e resolução de download."""

from __future__ import annotations

import hashlib
import mimetypes
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import aiofiles
from fastapi import HTTPException, Request, UploadFile

from media8_engine import storage_manager, wave_cutter
from media8_engine.config import Settings

UploadTarget = Literal["inbox", "references", "recipe", "hf_assets"]
FileScope = Literal["all", "inbox", "derived", "recipe", "hf", "renders"]

_CHUNK_SIZE = 1 << 20  # 1 MiB
_VIDEO_EXT = {".mov", ".mp4", ".m4v", ".mkv", ".webm", ".avi"}
_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".svg"}
_AUDIO_EXT = {".wav", ".mp3", ".m4a", ".aac", ".flac"}


def _validate_segment(seg: str, *, allow_empty: bool = False) -> str:
    clean = seg.strip()
    if not clean:
        if allow_empty:
            return ""
        raise HTTPException(status_code=400, detail="Nome de arquivo inválido/vazio.")
    if any(ord(c) < 32 for c in clean):
        raise HTTPException(status_code=400, detail="Caracteres de controle não permitidos no caminho.")
    if clean in (".", "..") or "/" in clean or "\\" in clean or ":" in clean:
        raise HTTPException(status_code=403, detail=f"Caminho não permitido: {seg!r}")
    if clean.startswith("."):
        raise HTTPException(status_code=403, detail=f"Arquivos ocultos não permitidos: {seg!r}")
    return clean


def sanitize_rel_subdir(raw: str | None) -> Path:
    if not raw or not raw.strip():
        return Path()
    text = raw.strip()
    if text.startswith(("/", "\\")) or "\\" in text or ":" in text:
        raise HTTPException(status_code=403, detail=f"Subdiretório inválido: {raw!r}")
    parts = [p for p in text.split("/") if p]
    safe_parts = [_validate_segment(p) for p in parts]
    return Path(*safe_parts) if safe_parts else Path()


def sanitize_filename(raw: str | None) -> str:
    if not raw:
        raise HTTPException(status_code=400, detail="filename obrigatório.")
    return _validate_segment(raw)


def _target_root(proj: Path, target: str) -> Path:
    mapping = {
        "inbox": proj / "inbox",
        "references": proj / "inbox" / "references",
        "recipe": proj / "recipe",
        "hf_assets": proj / "hf" / "assets",
    }
    if target not in mapping:
        raise HTTPException(status_code=400, detail=f"target inválido: {target!r}. Use {sorted(mapping)}.")
    return mapping[target]


def _resolve_strict(base: Path, candidate: Path) -> Path:
    base_res = base.resolve()
    cand_res = candidate.resolve()
    if cand_res != base_res and base_res not in cand_res.parents:
        raise HTTPException(status_code=403, detail=f"Caminho fora do escopo permitido ({base_res})")
    return cand_res


def ensure_project_hot_for_write(settings: Settings, project_id: str) -> Path:
    """Garante projeto em HOT; bloqueia com 409 se existir apenas em WARM/COLD."""
    try:
        st = storage_manager.project_storage_status(settings, project_id)
    except FileNotFoundError:
        return wave_cutter.init_project_skeleton(settings, project_id)

    tier = st.get("tier")
    if tier in ("WARM", "COLD"):
        raise HTTPException(
            status_code=409,
            detail=f"Projeto {project_id!r} está em tier {tier}. Faça transição para HOT antes de enviar arquivos.",
        )
    return wave_cutter.init_project_skeleton(settings, project_id)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(_CHUNK_SIZE), b""):
            h.update(block)
    return h.hexdigest()


async def _write_stream_atomic(
    *,
    proj: Path,
    dest: Path,
    target: str,
    project_id: str,
    chunks: AsyncIterator[bytes],
    overwrite: bool,
    expected_sha256: str | None,
    max_upload_mb: int,
) -> dict[str, Any]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.part.{uuid.uuid4().hex[:8]}")
    max_bytes = max(0, int(max_upload_mb)) * 1024 * 1024
    expected = expected_sha256.strip().lower() if expected_sha256 and expected_sha256.strip() else None

    h = hashlib.sha256()
    total = 0
    try:
        async with aiofiles.open(tmp, "wb") as out:
            async for chunk in chunks:
                if not chunk:
                    continue
                total += len(chunk)
                if max_bytes > 0 and total > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Upload excede o limite configurado de {max_upload_mb} MB.",
                    )
                h.update(chunk)
                await out.write(chunk)

        actual_sha = h.hexdigest()
        if expected and actual_sha != expected:
            raise HTTPException(
                status_code=400,
                detail=f"SHA-256 divergente: esperado {expected}, recebido {actual_sha}.",
            )

        rel_path = dest.relative_to(proj.resolve()).as_posix()
        if dest.exists():
            if not overwrite:
                existing_sha = _sha256_file(dest)
                if existing_sha == actual_sha:
                    tmp.unlink(missing_ok=True)
                    return {
                        "project_id": project_id,
                        "target": target,
                        "rel_path": rel_path,
                        "size_bytes": total,
                        "sha256": actual_sha,
                        "deduplicated": True,
                        "overwritten": False,
                    }
                raise HTTPException(
                    status_code=409,
                    detail=f"Arquivo já existe em {rel_path} com conteúdo diferente. Use overwrite=true.",
                )
            overwritten = True
        else:
            overwritten = False

        tmp.replace(dest)
        return {
            "project_id": project_id,
            "target": target,
            "rel_path": rel_path,
            "size_bytes": total,
            "sha256": actual_sha,
            "deduplicated": False,
            "overwritten": overwritten,
        }
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


async def stream_upload_multipart(
    settings: Settings,
    project_id: str,
    upload: UploadFile,
    *,
    target: str = "inbox",
    subdir: str = "",
    overwrite: bool = False,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    proj = ensure_project_hot_for_write(settings, project_id).resolve()
    root = _target_root(proj, target)
    sub = sanitize_rel_subdir(subdir)
    fname = sanitize_filename(upload.filename)
    dest = _resolve_strict(root, root / sub / fname)

    async def _gen() -> AsyncIterator[bytes]:
        while True:
            chunk = await upload.read(_CHUNK_SIZE)
            if not chunk:
                break
            yield chunk

    return await _write_stream_atomic(
        proj=proj,
        dest=dest,
        target=target,
        project_id=project_id,
        chunks=_gen(),
        overwrite=overwrite,
        expected_sha256=expected_sha256,
        max_upload_mb=settings.max_upload_mb,
    )


async def stream_upload_raw(
    settings: Settings,
    project_id: str,
    request: Request,
    *,
    filename: str,
    target: str = "inbox",
    subdir: str = "",
    overwrite: bool = False,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    proj = ensure_project_hot_for_write(settings, project_id).resolve()
    root = _target_root(proj, target)
    sub = sanitize_rel_subdir(subdir)
    fname = sanitize_filename(filename)
    dest = _resolve_strict(root, root / sub / fname)

    return await _write_stream_atomic(
        proj=proj,
        dest=dest,
        target=target,
        project_id=project_id,
        chunks=request.stream(),
        overwrite=overwrite,
        expected_sha256=expected_sha256,
        max_upload_mb=settings.max_upload_mb,
    )


def _kind_for_path(p: Path) -> str:
    ext = p.suffix.lower()
    if ext in _VIDEO_EXT:
        return "video"
    if ext in _IMAGE_EXT:
        return "image"
    if ext in _AUDIO_EXT:
        return "audio"
    if ext in (".json", ".html", ".md", ".txt", ".csv"):
        return "text"
    return "other"


def list_project_files(settings: Settings, project_id: str, scope: str = "all") -> dict[str, Any]:
    valid_scopes = ("all", "inbox", "derived", "recipe", "hf", "renders")
    if scope not in valid_scopes:
        raise HTTPException(status_code=400, detail=f"scope inválido: {scope!r}. Use {valid_scopes}.")

    proj = (settings.projects_dir / project_id).resolve()
    if not proj.is_dir():
        raise FileNotFoundError(f"Projeto não encontrado em HOT: {project_id}")

    scopes_to_scan = ("inbox", "derived", "recipe", "hf", "renders") if scope == "all" else (scope,)
    files: list[dict[str, Any]] = []
    for sc in scopes_to_scan:
        base = proj / sc
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(proj).parts
            if any(part.startswith(".") for part in rel_parts):
                continue
            rel = p.relative_to(proj).as_posix()
            st = p.stat()
            files.append(
                {
                    "rel_path": rel,
                    "scope": sc,
                    "name": p.name,
                    "kind": _kind_for_path(p),
                    "size_bytes": st.st_size,
                    "mtime": round(st.st_mtime, 3),
                    "download_url": f"/v1/projects/{quote(project_id)}/download?path={quote(rel)}",
                }
            )
    return {"project_id": project_id, "scope": scope, "count": len(files), "files": files}


def resolve_download_file(settings: Settings, project_id: str, rel_path: str, *, base_subdir: str | None = None) -> tuple[Path, str]:
    clean_rel = rel_path.strip()
    if not clean_rel or clean_rel.startswith(("/", "\\")) or "\\" in clean_rel or ":" in clean_rel or ".." in Path(clean_rel).parts:
        raise HTTPException(status_code=403, detail=f"Caminho inválido: {rel_path!r}")
    proj = (settings.projects_dir / project_id).resolve()
    root = (proj / base_subdir).resolve() if base_subdir else proj
    target = _resolve_strict(root, root / clean_rel)
    if not target.is_file():
        raise FileNotFoundError(f"Arquivo não encontrado: {rel_path}")
    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return target, media_type


def resolve_rea_target(
    settings: Settings,
    *,
    server_path: str | None = None,
    project_id: str | None = None,
    rel_path: str | None = None,
) -> Path:
    """Resolve alvo de referência para rea-video via server_path ou project_id + rel_path."""
    if project_id and rel_path:
        if any(c in project_id for c in ("/", "\\", "..")):
            raise HTTPException(status_code=400, detail="project_id inválido")
        path, _ = resolve_download_file(settings, project_id, rel_path)
        return path
    if server_path:
        base = settings.m8_studio_data.resolve()
        p = Path(server_path)
        target = p.resolve() if p.is_absolute() else (base / p).resolve()
        if target != base and base not in target.parents:
            raise HTTPException(status_code=403, detail=f"Caminho fora do escopo permitido ({base})")
        return target
    raise HTTPException(status_code=400, detail="Informe server_path ou (project_id e rel_path).")
