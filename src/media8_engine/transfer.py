"""Módulo de transferência LAN segura: streaming upload com SHA-256, listagem e resolução de download."""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import shutil
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import portalocker
from fastapi import HTTPException, Request, UploadFile

from pydantic import BaseModel, Field, model_validator

from media8_engine import media_identity, storage_format, storage_manager, wave_cutter
from media8_engine.config import Settings
from media8_engine.storage_guard import StorageConflict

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
    try:
        storage_format.path_key(clean)
    except storage_format.StorageIntegrityError as exc:
        raise HTTPException(status_code=400, detail=f"Nome incompatível com WARM v2: {seg!r}") from exc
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


_ROLE_TARGET = {"inbox": "inbox", "reference": "references", "recipe": "recipe", "asset": "hf_assets"}


class MediaPreflightRequest(BaseModel):
    role: Literal["inbox", "reference", "recipe", "asset"]
    filename: str | None = None
    target_rel: str | None = None
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    overwrite: bool = False
    idempotency_key: str | None = None

    @model_validator(mode="after")
    def require_destination(self):
        if bool(self.filename) == bool(self.target_rel):
            raise ValueError("Informe filename ou target_rel.")
        return self


class UploadReceipt(BaseModel):
    project_id: str
    target: UploadTarget
    rel_path: str
    size_bytes: int
    sha256: str
    deduplicated: bool
    overwritten: bool
    stored_path: str
    original_sha256: str
    stored_sha256: str
    role: str
    reused: bool
    action: str


class MediaReused(UploadReceipt):
    status: Literal["reused"] = "reused"


class MediaUploadRequired(BaseModel):
    status: Literal["upload_required"] = "upload_required"
    project_id: str
    target: UploadTarget
    stored_path: str
    filename: str
    subdir: str
    role: str
    original_sha256: str
    size_bytes: int
    overwrite: bool


def _destination(proj: Path, target: str, subdir: str, filename: str | None) -> Path:
    root = _target_root(proj, target)
    path = _resolve_strict(proj, _resolve_strict(root, root / sanitize_rel_subdir(subdir) / sanitize_filename(filename)))
    if path.relative_to(proj).as_posix().casefold() == media_identity.INDEX_PATH:
        raise HTTPException(status_code=403, detail="Caminho reservado para o índice de mídia.")
    return path


def _role(proj: Path, path: Path, target: str) -> str:
    if target == "inbox" and path.relative_to(proj).as_posix().casefold().startswith("inbox/references/"):
        return "reference"
    return next(role for role, folder in _ROLE_TARGET.items() if folder == target)


def _identity_lock(settings: Settings, project: Path):
    locks = settings.state_dir / "storage-locks"
    locks.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(("media:" + str(project).casefold()).encode()).hexdigest()
    return portalocker.Lock(locks / (name + ".lock"), mode="ab", timeout=120)


def _receipt(record: dict, project_id: str, target: str, *, reused: bool, overwritten: bool = False) -> dict:
    return UploadReceipt(
        project_id=project_id, target=target, rel_path=record["stored_path"],
        size_bytes=record["original_size"], sha256=record["original_sha256"],
        deduplicated=reused, overwritten=overwritten, stored_path=record["stored_path"],
        original_sha256=record["original_sha256"], stored_sha256=record["stored_sha256"],
        role=record["role"], reused=reused, action=record["action"],
    ).model_dump()


def _existing_digest(dest: Path, path: str, sha: str, overwrite: bool) -> str | None:
    if not dest.exists():
        return None
    existing = media_identity.sha256_file(dest) if dest.is_file() else None
    if not dest.is_file() or (existing != sha and not overwrite):
        raise HTTPException(409, detail={
            "code": "destination_conflict", "stored_path": path, "stored_sha256": existing,
            "message": "Destino ocupado. Use overwrite=true para substituir um arquivo.",
        })
    return existing


def _reuse(proj: Path, records: list[dict], path: str, role: str, sha: str, size: int) -> dict | None:
    record = media_identity.locate(proj, records, role, sha, size)
    if record and media_identity.add_alias(record, path):
        media_identity.save(proj, records)
    return record


def preflight(settings: Settings, project_id: str, req: MediaPreflightRequest) -> dict:
    proj = (settings.projects_dir / project_id).resolve()
    if not proj.is_dir():
        try:
            state = storage_manager.project_storage_status(settings, project_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, detail="Projeto não encontrado. Inicialize o projeto antes do preflight.") from exc
        raise HTTPException(409, detail=f"Projeto está em {state['tier']}. Restaure para HOT.")
    target = _ROLE_TARGET[req.role]
    root = _target_root(proj, target)
    subdir = ""
    filename = req.filename
    if req.target_rel:
        relative = sanitize_rel_subdir(req.target_rel)
        try:
            within_root = relative.relative_to(root.relative_to(proj))
        except ValueError as exc:
            raise HTTPException(403, detail="Destino fora da raiz do papel de mídia.") from exc
        subdir = within_root.parent.as_posix() if within_root.parent != Path(".") else ""
        filename = within_root.name
    dest = _destination(proj, target, subdir, filename)
    if _role(proj, dest, target) != req.role:
        raise HTTPException(400, detail="O destino pertence a outro papel de mídia.")
    rel = dest.relative_to(proj).as_posix()
    sha = req.sha256.lower()
    try:
        with _identity_lock(settings, proj):
            existing = _existing_digest(dest, rel, sha, req.overwrite)
            if existing is None or existing == sha:
                record = _reuse(proj, media_identity.load(proj), rel, req.role, sha, req.size_bytes)
                if record:
                    return MediaReused(**_receipt(record, project_id, target, reused=True)).model_dump()
            limit = settings.max_upload_mb * 1024 * 1024
            if limit > 0 and req.size_bytes > limit:
                raise HTTPException(413, detail="O arquivo excede o limite de upload configurado.")
            parent = dest.parent
            while not parent.exists():
                parent = parent.parent
            if not parent.is_dir():
                raise HTTPException(409, detail="Um componente do destino não é um diretório.")
            if shutil.disk_usage(parent).free < req.size_bytes:
                raise HTTPException(507, detail="Espaço insuficiente no volume do projeto.")
    except portalocker.exceptions.LockException as exc:
        raise StorageConflict("Índice de mídia ocupado. Tente novamente.") from exc
    return MediaUploadRequired(
        project_id=project_id, target=target, stored_path=rel, filename=dest.name, subdir=subdir,
        role=req.role, original_sha256=sha, size_bytes=req.size_bytes, overwrite=req.overwrite,
    ).model_dump()


def _commit_upload(settings, proj, dest, tmp, target, project_id, sha, total, overwrite, origin):
    path = dest.relative_to(proj).as_posix()
    role = _role(proj, dest, target)
    try:
        with _identity_lock(settings, proj):
            existing = _existing_digest(dest, path, sha, overwrite)
            records = media_identity.load(proj)
            if existing is None or existing == sha:
                record = _reuse(proj, records, path, role, sha, total)
                if record:
                    return _receipt(record, project_id, target, reused=True)
            record = media_identity.commit(records, path, role, sha, total, origin)
            if existing != sha:
                tmp.replace(dest)
            media_identity.save(proj, records)
            return _receipt(record, project_id, target, reused=existing == sha,
                            overwritten=existing is not None and existing != sha)
    except portalocker.exceptions.LockException as exc:
        raise StorageConflict("Índice de mídia ocupado. Tente novamente.") from exc


async def _write_stream_atomic(
    *,
    settings: Settings,
    proj: Path,
    dest: Path,
    target: str,
    project_id: str,
    chunks: AsyncIterator[bytes],
    overwrite: bool,
    expected_sha256: str | None,
    origin: str = "upload",
) -> dict[str, Any]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.part")
    max_upload_mb = settings.max_upload_mb
    max_bytes = max_upload_mb * 1024 * 1024
    expected = expected_sha256.strip().lower() if expected_sha256 else None
    h = hashlib.sha256()
    total = 0
    try:
        with tmp.open("xb") as out:
            async for chunk in chunks:
                total += len(chunk)
                if max_bytes > 0 and total > max_bytes:
                    raise HTTPException(413, detail=f"Upload excede o limite configurado de {max_upload_mb} MB.")
                h.update(chunk)
                out.write(chunk)

        actual_sha = h.hexdigest()
        if expected and actual_sha != expected:
            raise HTTPException(400, detail=f"SHA-256 divergente: esperado {expected}, recebido {actual_sha}.")

        # Once publication starts, keep the storage fence and the stage alive until it finishes.
        commit = asyncio.create_task(asyncio.to_thread(
            _commit_upload, settings, proj, dest, tmp, target, project_id, actual_sha, total, overwrite, origin,
        ))
        try:
            return await asyncio.shield(commit)
        except asyncio.CancelledError:
            await asyncio.shield(commit)
            raise
    finally:
        tmp.unlink(missing_ok=True)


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
    dest = _destination(proj, target, subdir, upload.filename)

    async def _gen() -> AsyncIterator[bytes]:
        while True:
            chunk = await upload.read(_CHUNK_SIZE)
            if not chunk:
                break
            yield chunk

    return await _write_stream_atomic(
        settings=settings,
        proj=proj,
        dest=dest,
        target=target,
        project_id=project_id,
        chunks=_gen(),
        overwrite=overwrite,
        expected_sha256=expected_sha256,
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
    dest = _destination(proj, target, subdir, filename)

    return await _write_stream_atomic(
        settings=settings,
        proj=proj,
        dest=dest,
        target=target,
        project_id=project_id,
        chunks=request.stream(),
        overwrite=overwrite,
        expected_sha256=expected_sha256,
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
            role = next((role for prefixes, role in (
                (("hf/assets/stock/", "derived/brolls/"), "broll"),
                (("hf/assets/cutouts/", "derived/cutouts/"), "cutout"),
            ) if rel.startswith(prefixes)), None)
            files.append(
                {
                    "rel_path": rel,
                    "scope": sc,
                    **({"role": role, "stored_path": rel} if role else {}),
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
        relative = target.relative_to(proj).as_posix()
        if relative in (wave_cutter.CANONICAL_CUT, wave_cutter.LEGACY_CUT):
            target = _resolve_strict(proj, wave_cutter.resolve_cut_source(proj, relative))
        elif relative == "renders/portao.png":
            target = _resolve_strict(proj, proj / "hf" / "renders" / "portao.png")
        else:
            for canonical, legacy in (("hf/assets/stock/", "derived/brolls/"),
                                      ("hf/assets/cutouts/", "derived/cutouts/")):
                if relative.startswith(canonical):
                    target = _resolve_strict(proj, proj / (legacy + relative.removeprefix(canonical)))
                    break
                if relative.startswith(legacy):
                    target = _resolve_strict(proj, proj / (canonical + relative.removeprefix(legacy)))
                    break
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
