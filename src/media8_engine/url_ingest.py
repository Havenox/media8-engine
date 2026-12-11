"""Orquestração determinística de ingestão por URL (`inspect`, `return`, `rea_analyze`, `save_*`)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import aiofiles
from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from media8_engine import asset_curator, clients, transfer
from media8_engine.config import Settings
from media8_engine.gpu_lock import GpuLockManager
from media8_engine.schemas import IngestUrlRequest

_CHUNK_BYTES = 1 << 20
_METRIC_HEADERS = {
    "extract_download_ms": ("X-Media-Extract-Download-Ms", int),
    "queue_ms": ("X-Media-Queue-Ms", int),
    "normalize_ms": ("X-Media-Normalize-Ms", int),
    "input_bytes": ("X-Media-Input-Bytes", int),
    "output_bytes": ("X-Media-Output-Bytes", int),
    "input_resolution": ("X-Media-Input-Resolution", str),
    "output_resolution": ("X-Media-Output-Resolution", str),
    "encoder_used": ("X-Media-Encoder-Used", str),
    "gpu_fallback_reason": ("X-Media-Gpu-Fallback-Reason", str),
    "remux_only": ("X-Media-Remux-Only", lambda value: value.lower() == "true"),
}


def _media_headers_dict(headers: Any) -> dict[str, Any]:
    title_raw = headers.get("x-source-title") or ""
    dur_raw = headers.get("x-media-duration") or ""
    w_raw = headers.get("x-media-width") or ""
    h_raw = headers.get("x-media-height") or ""
    sz_raw = headers.get("x-media-size-bytes") or ""
    return {
        "sha256": (headers.get("x-media-sha256") or "").strip().lower() or None,
        "size_bytes": int(sz_raw) if sz_raw.isdigit() else None,
        "duration": float(dur_raw) if dur_raw else None,
        "width": int(w_raw) if w_raw.isdigit() else None,
        "height": int(h_raw) if h_raw.isdigit() else None,
        "transcoded": (headers.get("x-media-transcoded") or "").lower() == "true",
        "extractor": headers.get("x-source-extractor") or "unknown",
        "platform": headers.get("x-source-platform") or "generic",
        "title": unquote(title_raw) if title_raw else "media",
        "auth_mode": headers.get("x-auth-mode") or "anonymous",
        **{key: convert(value) for key, (header, convert) in _METRIC_HEADERS.items()
           if (value := headers.get(header.lower())) is not None},
    }


def _safe_mp4_name(target_name: str | None, meta: dict[str, Any]) -> str:
    if target_name and target_name.strip():
        clean = transfer.sanitize_filename(target_name.strip())
    else:
        raw_title = re.sub(r"[^A-Za-z0-9._-]+", "_", str(meta.get("title") or "")).strip("._-")[:36]
        plat = re.sub(r"[^a-z0-9]+", "", str(meta.get("platform") or "media").lower()) or "media"
        sha_short = (meta.get("sha256") or uuid.uuid4().hex)[:8]
        stem = f"{plat}_{raw_title}_{sha_short}" if raw_title else f"{plat}_{sha_short}"
        clean = transfer.sanitize_filename(stem)
    if not clean.lower().endswith(".mp4"):
        clean = f"{Path(clean).stem}.mp4"
    return clean


def _require_hot_project(settings: Settings, project_id: str | None) -> Path:
    if not project_id or not project_id.strip() or any(c in project_id for c in ("/", "\\", "..")):
        raise HTTPException(status_code=400, detail="project_id válido é obrigatório para intents save_*.")
    return transfer.ensure_project_hot_for_write(settings, project_id.strip()).resolve()


def _append_provenance(proj: Path, entry: dict[str, Any]) -> None:
    try:
        recipe_dir = proj / "recipe"
        recipe_dir.mkdir(parents=True, exist_ok=True)
        with (recipe_dir / "ingest_sources.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.time(), **entry}, ensure_ascii=False) + "\n")
    except Exception:
        pass


async def _stream_to_temp_file(dl_resp: Any, dest: Path, expected_sha256: str | None) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    total = 0
    async with aiofiles.open(dest, "wb") as out:
        async for chunk in dl_resp.aiter_bytes(_CHUNK_BYTES):
            if not chunk:
                continue
            total += len(chunk)
            h.update(chunk)
            await out.write(chunk)
    if expected_sha256 and h.hexdigest() != expected_sha256:
        raise HTTPException(
            status_code=400,
            detail=f"SHA-256 divergente no stream do downloader: esperado {expected_sha256}, recebido {h.hexdigest()}.",
        )
    return total


async def handle_ingest_url(
    settings: Settings,
    gpu_lock: GpuLockManager,
    req: IngestUrlRequest,
) -> dict[str, Any] | StreamingResponse:
    if req.intent == "inspect":
        return await clients.inspect_url_via_downloader(settings, url=req.url)

    policy = {}
    if req.max_resolution is not None:
        policy["max_resolution"] = req.max_resolution
    if req.normalize_mode is not None:
        policy["normalize_mode"] = req.normalize_mode
    elif req.normalize_h264:
        policy["normalize_mode"] = "fast" if req.intent in ("return", "save_asset") else "edit"

    if req.intent == "return":
        stack, dl_resp = await clients.open_downloader_stream(
            settings,
            url=req.url,
            max_height=req.max_height,
            normalize_h264=req.normalize_h264,
            **policy,
        )
        meta = _media_headers_dict(dl_resp.headers)
        filename = _safe_mp4_name(req.target_name, meta)
        resp_headers = {
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Media-Sha256": meta["sha256"] or "",
            "X-Media-Duration": "" if meta["duration"] is None else str(meta["duration"]),
            "X-Media-Width": "" if meta["width"] is None else str(meta["width"]),
            "X-Media-Height": "" if meta["height"] is None else str(meta["height"]),
            "X-Media-Transcoded": "true" if meta["transcoded"] else "false",
            "X-Source-Extractor": str(meta["extractor"]),
            "X-Source-Platform": str(meta["platform"]),
            "X-Source-Title": quote(str(meta["title"])[:160], safe=""),
            "X-Auth-Mode": str(meta["auth_mode"]),
        }
        for header, _ in _METRIC_HEADERS.values():
            if (value := dl_resp.headers.get(header.lower())) is not None:
                resp_headers[header] = value
        if meta["size_bytes"] is not None:
            resp_headers["Content-Length"] = str(meta["size_bytes"])

        async def _pass_through() -> AsyncIterator[bytes]:
            try:
                async for chunk in dl_resp.aiter_bytes(_CHUNK_BYTES):
                    if chunk:
                        yield chunk
            finally:
                await stack.aclose()

        return StreamingResponse(_pass_through(), media_type="video/mp4", headers=resp_headers)

    if req.intent == "rea_analyze":
        from . import ref_profiles as refs
        info = await clients.inspect_url_via_downloader(settings, url=req.url)
        pub = refs.publication(info, req.url)
        root = refs.library_root(settings)
        wanted = refs.options(settings, req.lang, req.ocr, req.stems, req.packaging)
        variant = {"max_height": req.max_height, "normalize_h264": req.normalize_h264}
        if req.max_resolution is not None:
            variant["max_resolution"] = req.max_resolution
        variant.update(policy)
        async with refs.flight(root,"url:"+refs.publication_key(pub)):
            cached = refs.for_publication(root, pub, wanted, variant, req.refresh)
            if cached:
                async with refs.flight(root,"profile:"+cached["id"]):
                    refs.remember(root,cached,pub)
                    await refs.retry_cleanup(settings,cached)
                result=refs.response(root,cached)
                refs.bind(settings,req.project_id,result)
                return {"intent":"rea_analyze", "url":req.url,"media":cached["variant"],"rea":result}
            stage_dir = settings.ingest_tmp_dir / f"rea_{uuid.uuid4().hex[:10]}"
            stage_dir.mkdir(parents=True, exist_ok=True)
            tmp_mp4 = stage_dir / "reference.mp4"
            try:
                stack, dl_resp = await clients.open_downloader_stream(
                    settings,
                    url=req.url,
                    max_height=req.max_height,
                    normalize_h264=req.normalize_h264,
                    **policy,
                )
                meta = _media_headers_dict(dl_resp.headers)
                try:
                    await _stream_to_temp_file(dl_resp, tmp_mp4, meta["sha256"])
                finally:
                    await stack.aclose()

                rea_res = await clients.analyze_file_via_rea(
                    settings,
                    gpu_lock,
                    file_path=tmp_mp4,
                    pub=pub, variant={**meta,"request":variant}, refresh=req.refresh,
                    lang=req.lang,
                    ocr=req.ocr,
                    stems=req.stems,
                    packaging=req.packaging,
                )
                refs.bind(settings,req.project_id,rea_res)
                return {"intent": "rea_analyze", "url": req.url, "media": meta, "rea": rea_res}
            finally:
                shutil.rmtree(stage_dir, ignore_errors=True)

    # save_inbox | save_reference | save_asset
    proj = _require_hot_project(settings, req.project_id)
    project_id = proj.name

    stack, dl_resp = await clients.open_downloader_stream(
        settings,
        url=req.url,
        max_height=req.max_height,
        normalize_h264=req.normalize_h264,
        **policy,
    )
    meta = _media_headers_dict(dl_resp.headers)
    safe_name = _safe_mp4_name(req.target_name, meta)

    if req.intent in ("save_inbox", "save_reference"):
        target = "inbox" if req.intent == "save_inbox" else "references"
        root = transfer._target_root(proj, target)
        sub = transfer.sanitize_rel_subdir(req.subdir)
        dest = transfer._resolve_strict(root, root / sub / safe_name)
        try:
            write_res = await transfer._write_stream_atomic(
                proj=proj,
                dest=dest,
                target=target,
                project_id=project_id,
                chunks=dl_resp.aiter_bytes(_CHUNK_BYTES),
                overwrite=req.overwrite,
                expected_sha256=meta["sha256"],
                max_upload_mb=settings.max_upload_mb,
            )
        finally:
            await stack.aclose()

        _append_provenance(proj, {"intent": req.intent, "url": req.url, "rel_path": write_res["rel_path"], "media": meta})
        return {"intent": req.intent, "url": req.url, "media": meta, **write_res}

    # save_asset -> derived/brolls/ + hf/assets/stock/ com -g 12 quando prepare_broll=True
    broll_dst = proj / "derived" / "brolls" / safe_name
    if broll_dst.exists() and not req.overwrite:
        await stack.aclose()
        raise HTTPException(
            status_code=409,
            detail=f"B-roll {broll_dst.name!r} já existe em derived/brolls/. Use overwrite=true.",
        )

    stage_dir = settings.ingest_tmp_dir / f"asset_{uuid.uuid4().hex[:10]}"
    stage_dir.mkdir(parents=True, exist_ok=True)
    tmp_mp4 = stage_dir / safe_name
    try:
        try:
            await _stream_to_temp_file(dl_resp, tmp_mp4, meta["sha256"])
        finally:
            await stack.aclose()

        async def prepare():
            return await asyncio.to_thread(
                asset_curator.prepare_broll_asset,
                settings, project_id, source_path=tmp_mp4, output_name=safe_name,
                reencode_gop12=req.prepare_broll,
            )

        if req.prepare_broll:
            async with gpu_lock.hold("media8-engine", "nvenc-fast", "ingest-broll"):
                prep_res = await prepare()
        else:
            prep_res = await prepare()
        _append_provenance(proj, {"intent": "save_asset", "url": req.url, "rel_path": prep_res["rel_path"], "media": meta})
        return {"intent": "save_asset", "url": req.url, "media": meta, **prep_res}
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
