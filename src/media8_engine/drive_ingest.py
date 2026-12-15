"""Shared REST/MCP application service for selective Google Drive imports."""

import asyncio
import hashlib
import json
import time
from collections import Counter, deque
from contextlib import asynccontextmanager, suppress
from pathlib import PurePosixPath
from typing import Literal
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator

from . import media_identity, media_portaria, media_staging, transfer
from .drive_api import (
    EXPORT_LIMIT, EXPORTS, FOLDER, LARGE_BLOB, NATIVE, TOKEN,
    ApiKeyDriveAuthProvider, DriveApi, DriveError, EnvDriveSettingsProvider, blob_size, disk_call,
)
from .drive_catalog import (
    ACTIVE, DOC_LIMIT, RECIPE_LIMIT, Catalog, Publication, checked_path, file_fingerprint,
    project_path, timestamp, verified_file,
)
from .drive_scan import MAX_LINKS, scan
from .job_queue import current_job, report_parent_resource_state
from .storage_guard import StorageConflict, mutation

ROLES = {"inbox": "inbox", "asset": "hf_assets", "reference": "references", "doc": "doc", "recipe": "recipe"}
RESERVED = {"source_links.json", "media_identity.json", "inbox_manifest.json", "transfer_manifest.json"}
CONTAINERS = {".docx": "word/document.xml", ".pptx": "ppt/presentation.xml", ".xlsx": "xl/workbook.xml"}
DOCS = {".pdf", ".txt", ".md", ".csv", *CONTAINERS}
MEDIA = transfer._VIDEO_EXT | media_portaria.IMAGE_EXTENSIONS | media_portaria.AUDIO_EXTENSIONS
TERMINAL = {"ingested", "failed", "skipped", "cancelled"}


class ScanRequest(BaseModel, extra="forbid"):
    links: list[str] | None = Field(default=None, min_length=1, max_length=MAX_LINKS)


class Selection(BaseModel, extra="forbid"):
    drive_file_id: str = Field(pattern=f"^{TOKEN.pattern}$")
    role: Literal["inbox", "asset", "reference", "doc", "recipe"]
    target_name: str | None = Field(default=None, max_length=140)
    normalize: Literal["auto", "off"] = "auto"
    ref_resolution: Literal["720p", "1080p"] = "720p"
    allow_sdr_master_transcode: bool = False

    @model_validator(mode="after")
    def validate_options(self):
        if self.role != "reference" and "ref_resolution" in self.model_fields_set:
            raise ValueError("ref_resolution requer role=reference")
        if self.role != "inbox" and "allow_sdr_master_transcode" in self.model_fields_set:
            raise ValueError("allow_sdr_master_transcode requer role=inbox")
        if self.role in {"doc", "recipe"} and "normalize" in self.model_fields_set:
            raise ValueError("normalize requer um papel de mídia")
        return self


class IngestRequest(BaseModel, extra="forbid"):
    scan_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    items: list[Selection] = Field(min_length=1, max_length=200)
    request_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,128}$")
    batch_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,128}$")


class DownloadSlots:
    """Strict FIFO admission. A large waiter drains the three small slots."""

    def __init__(self):
        self.condition = asyncio.Condition()
        self.waiters = deque()
        self.used = 0

    @asynccontextmanager
    async def hold(self, large: bool):
        slots = 3 if large else 1
        ticket = object()
        async with self.condition:
            self.waiters.append(ticket)
            try:
                await self.condition.wait_for(lambda: self.waiters[0] is ticket and self.used + slots <= 3)
            finally:
                self.waiters.remove(ticket)
                self.condition.notify_all()
            self.used += slots
        try:
            yield
        finally:
            async with self.condition:
                self.used -= slots
                self.condition.notify_all()


def _matching_source(node: dict, entry: dict) -> bool:
    if node["drive_file_id"] != entry["drive_file_id"] or node["mime_type"] != entry.get("mime_type"):
        return False
    if node["md5_checksum"]:
        return (node["md5_checksum"], node["size_bytes"]) == (
            entry.get("md5_checksum"), entry.get("size_bytes"))
    if node["export_mime_type"]:
        return bool(node["drive_version"]) and (node["drive_version"], node["export_mime_type"]) == (
            entry.get("drive_version"), entry.get("export_mime_type"))
    return bool(node["head_revision_id"] and node["size_bytes"] is not None) and (
        node["head_revision_id"], node["size_bytes"]) == (entry.get("head_revision_id"), entry.get("size_bytes"))


def _expected_version(node: dict, meta: dict) -> bool:
    return (
        meta.get("id") == node["drive_file_id"] and meta.get("mimeType") == node["mime_type"]
        and (blob_size(meta), meta.get("md5Checksum"), meta.get("version"), meta.get("headRevisionId"))
        == (node["size_bytes"], node["md5_checksum"], node["drive_version"], node["head_revision_id"])
    )


def _destination(project, node: dict, selection: Selection):
    path = PurePosixPath(node["relative_path"])
    name = selection.target_name if selection.target_name is not None else path.name
    name = transfer.sanitize_filename(name)
    rel_dirs = path.parent.parts
    mime = node["mime_type"]
    export = EXPORTS.get(mime)
    if export and selection.role == "doc":
        name = str(PurePosixPath(name).with_suffix(export[1]))
    reason = node.get("reason")
    if reason:
        raise DriveError(reason)
    if mime == FOLDER or not node["selectable"]:
        raise DriveError("drive_selection_invalid")
    target = ROLES[selection.role]
    if selection.role == "asset":
        rel_dirs = ("stock", *rel_dirs)
    if selection.role == "recipe":
        rel_dirs = ("imports", *rel_dirs)
    if selection.role == "inbox" and rel_dirs and rel_dirs[0].casefold() == "references":
        rel_dirs = (f"drive-{node['source_id'][:12]}", *rel_dirs)
    original_suffix = path.suffix.lower()
    suffix = PurePosixPath(name).suffix.lower()
    if suffix:
        name = str(PurePosixPath(name).with_suffix(suffix))
    if export:
        original_suffix = export[1]
    if name.casefold() in RESERVED:
        raise DriveError("drive_path_reserved", 409)
    if selection.role == "doc":
        if original_suffix not in DOCS or suffix != original_suffix or mime == "text/html":
            raise DriveError("drive_document_type_unsupported")
    elif selection.role == "recipe":
        if original_suffix != ".json" or suffix != ".json" or mime == "text/html":
            raise DriveError("drive_recipe_type_unsupported")
    elif (mime.startswith(NATIVE) or original_suffix not in MEDIA or suffix not in MEDIA):
        raise DriveError("drive_media_type_unsupported")
    root = transfer._target_root(project, target).relative_to(project).as_posix()
    relative = "/".join((root, *rel_dirs, name))
    if len(relative.encode("utf-16-le")) // 2 > 220:
        raise DriveError("drive_path_too_long", 409)
    return checked_path(project, relative)


def _validate_document(path, role: str) -> None:
    try:
        if role == "recipe":
            with path.open(encoding="utf-8-sig") as source:
                value = json.load(source)
            if not isinstance(value, (dict, list)):
                raise ValueError
        elif path.suffix == ".pdf":
            with path.open("rb") as source:
                if not source.read(1024).lstrip().startswith(b"%PDF-"):
                    raise ValueError
        elif path.suffix in CONTAINERS:
            with ZipFile(path) as source:
                names = set(source.namelist())
                if CONTAINERS[path.suffix] not in names or "[Content_Types].xml" not in names:
                    raise ValueError
                if any("vbaproject" in name.lower() or "/activex/" in name.lower() for name in names):
                    raise ValueError
        else:
            with path.open(encoding="utf-8-sig") as source:
                while block := source.read(65536):
                    if "\0" in block:
                        raise ValueError
    except (ValueError, BadZipFile, RecursionError):
        raise DriveError("drive_document_invalid") from None


class DriveIngestion:
    def __init__(self, settings, queue, scheduler, cpu_pool, *, settings_provider=None,
                 auth_provider=None, transport=None):
        self.settings = settings
        self.queue = queue
        self.scheduler = scheduler
        self.cpu_pool = cpu_pool
        self.settings_provider = settings_provider or EnvDriveSettingsProvider(settings)
        self.auth_provider = auth_provider or ApiKeyDriveAuthProvider()
        self.transport = transport
        self.download_slots = DownloadSlots()
        self.pipeline_slots = asyncio.Semaphore(5)
        self.inflight = {}

    @asynccontextmanager
    async def item_admission(self, catalog, entry):
        key = (catalog.project, entry["drive_file_id"], entry["assigned_role"],
               json.dumps(entry["options"], sort_keys=True))
        lock, count = self.inflight.setdefault(key, (asyncio.Lock(), 0))
        self.inflight[key] = (lock, count + 1)
        try:
            async with lock, self.pipeline_slots:
                yield
        finally:
            _, count = self.inflight[key]
            if count == 1:
                self.inflight.pop(key)
            else:
                self.inflight[key] = (lock, count - 1)

    def configured(self) -> bool:
        return self.settings_provider.resolve("").configured

    @asynccontextmanager
    async def api(self, project_id: str):
        headers = self.auth_provider.headers(self.settings_provider.resolve(project_id))
        transport = self.transport() if callable(self.transport) else self.transport
        async with httpx.AsyncClient(timeout=httpx.Timeout(45, connect=10), trust_env=False,
                                     limits=httpx.Limits(max_connections=6), transport=transport) as client:
            yield DriveApi(client, headers, self.settings.google_drive_page_size)

    def catalog(self, project_id: str) -> Catalog:
        return Catalog(self.settings, project_path(self.settings, project_id))

    async def scan(self, project_id: str, request: ScanRequest) -> dict:
        catalog = self.catalog(project_id)
        await asyncio.to_thread(catalog.reconcile)
        async with self.api(project_id) as api:
            scan_id = await scan(api, catalog, request.links)
        result = await asyncio.to_thread(self.sources, project_id, scan_id)
        result["complete"] = all(s["scan_status"] == "complete" for s in result["sources"])
        return result

    def sources(self, project_id: str, scan_id: str | None = None,
                cursor: str | None = None, limit: int = 100) -> dict:
        catalog = self.catalog(project_id)
        catalog.reconcile()
        document = catalog.load()
        revision = document["catalog_revision"]
        sources = document["sources"]
        if scan_id:
            sources = [source for source in sources if source["last_scan_id"] == scan_id]
            if not sources:
                raise DriveError("drive_scan_stale", 409)
        roots = {source["source_id"] for source in sources}
        nodes = [node for node in document["nodes"] if not scan_id or (
            node["source_id"] in roots and node["scan_id"] == scan_id
        )]
        nodes.sort(key=lambda node: (node["source_id"], node["relative_path"].casefold(), node["node_id"]))
        offset = 0
        if cursor:
            try:
                cursor_rev, offset = (int(part) for part in cursor.split(":"))
                if cursor_rev != revision or offset < 0:
                    raise DriveError("drive_cursor_stale", 409)
            except ValueError:
                raise DriveError("drive_cursor_invalid", 400) from None
        if not 1 <= limit <= 500:
            raise DriveError("drive_page_limit_invalid", 400)
        by_file = {}
        for item in document["ingestions"]:
            by_file.setdefault(item["drive_file_id"], []).append(item)
        page = []
        for node in nodes[offset:offset + limit]:
            records = []
            availability = False
            for item in by_file.get(node["drive_file_id"], []):
                item = item.copy()
                if item["status"] in ACTIVE and self.queue is not None:
                    job = self.queue.get_job(item["job_id"])
                    if job and job["status"] in {"failed", "cancelled"}:
                        item["status"] = job["status"]
                        item["error"] = {"code": "drive_job_interrupted", "retryable": True}
                if item["status"] == "ingested":
                    path = catalog.project / item["stored_path"]
                    item["local_availability"] = "present" if path.is_file() else "missing"
                    availability |= path.is_file() and _matching_source(node, item)
                records.append(item)
            page.append({**node, "already_ingested": availability, "ingestions": records})
        return {"project_id": project_id, "catalog_revision": revision,
                "scan_id": scan_id or document.get("last_scan_id"), "sources": sources,
                "nodes": page, "count": len(nodes),
                "next_cursor": f"{revision}:{offset + limit}" if offset + limit < len(nodes) else None}

    async def ingest(self, project_id: str, request: IngestRequest) -> dict:
        if self.queue is None:
            raise DriveError("drive_queue_unavailable", 503)
        self.auth_provider.headers(self.settings_provider.resolve(project_id))
        catalog = self.catalog(project_id)
        await asyncio.to_thread(catalog.reconcile)
        fingerprint = hashlib.sha256(request.model_dump_json().encode()).hexdigest()
        operation_id = uuid4().hex
        entries, selected = [], []
        with catalog.update():
            document = catalog.load()
            operations = document.setdefault("operations", {})
            previous = operations.get(request.request_id) if request.request_id else None
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise DriveError("drive_request_conflict", 409)
                return previous["ticket"]
            roots = {source["source_id"] for source in document["sources"] if source["last_scan_id"] == request.scan_id}
            if not roots:
                raise DriveError("drive_scan_stale", 409)
            nodes = {}
            for node in sorted(document["nodes"], key=lambda item: (
                    bool(item.get("shortcut_id")), item["relative_path"], item["node_id"])):
                if node["source_id"] in roots and node["scan_id"] == request.scan_id:
                    nodes.setdefault(node["drive_file_id"], node)
            seen = set()
            for selection in request.items:
                node = nodes.get(selection.drive_file_id)
                pair = selection.drive_file_id, selection.role
                if node is None or pair in seen:
                    raise DriveError("drive_selection_invalid")
                destination = _destination(catalog.project, node, selection)
                selected.append((node, selection, destination))
                seen.add(pair)
                attempt = 1 + sum((item["drive_file_id"], item["assigned_role"]) == pair
                                  for item in document["ingestions"])
                entries.append({
                    "operation_id": operation_id, "ingestion_id": uuid4().hex, "attempt": attempt,
                    "drive_file_id": selection.drive_file_id, "assigned_role": selection.role,
                    "options": selection.model_dump(exclude_defaults=True, exclude={"drive_file_id", "role"}),
                    "status": "queued", "error": None,
                    "stored_path": None, "original_sha256": None, "stored_sha256": None,
                    "bytes_received": 0, "downloaded_bytes": 0,
                    "bytes_expected": None if node["export_mime_type"] else node["size_bytes"],
                    "updated_at": timestamp(), **{key: node[key] for key in (
                        "drive_version", "md5_checksum", "head_revision_id", "size_bytes",
                        "mime_type", "export_mime_type", "name", "relative_path",
                    )},
                })

            async def run():
                return await self._run(catalog, selected, entries)

            ticket = self.queue.submit_async(run, project_id=project_id, operation="drive:ingest",
                                             batch_id=request.batch_id,
                                             initial_progress={"counts": {"queued": len(entries)}})
            ticket = {**ticket, "operation_id": operation_id, "accepted": len(entries),
                      "status_url": f"/v1/jobs/{ticket['job_id']}"}
            for entry in entries:
                entry["job_id"] = ticket["job_id"]
            document["ingestions"].extend(entries)
            if request.request_id:
                operations[request.request_id] = {"fingerprint": fingerprint, "ticket": ticket}
            try:
                catalog.save(document)
            except BaseException:
                self.queue.cancel_job(ticket["job_id"])
                raise
        return ticket

    async def _run(self, catalog, selected, entries):
        execution = current_job.get()
        last_progress = 0.0

        def progress(force=False):
            nonlocal last_progress
            if not force and time.monotonic() - last_progress < 0.3:
                return
            last_progress = time.monotonic()
            execution.record_progress({
                "counts": dict(Counter(item["status"] for item in entries)),
                "expected_bytes_known": sum(item["bytes_expected"] or 0 for item in entries),
                "items_with_unknown_size": sum(item["bytes_expected"] is None for item in entries),
                "downloaded_bytes": sum(item["downloaded_bytes"] for item in entries),
                "items": entries,
            })

        async def process(api, node, selection, destination, entry):
            def phase(state):
                entry.update(status=state, updated_at=timestamp())
                progress()

            def update(total, downloaded):
                entry.update(bytes_received=total, downloaded_bytes=downloaded)
                progress()

            try:
                async with self.item_admission(catalog, entry):
                    execution.checkpoint()
                    await self._item(api, catalog, node, selection, destination, entry,
                                     phase, update, execution.checkpoint)
            except asyncio.CancelledError:
                if entry["status"] not in TERMINAL:
                    entry.update(status="cancelled", error={"code": "drive_cancelled", "retryable": True})
            except DriveError as error:
                if entry["status"] != "ingested":
                    entry.update(status="skipped" if error.code == "doc_retention_limit" else "failed",
                                 error=error.detail)
            except StorageConflict:
                entry.update(status="failed", error={"code": "drive_storage_conflict", "retryable": True})
            except HTTPException as error:
                code = {409: "destination_conflict", 507: "drive_insufficient_storage"}.get(error.status_code)
                entry.update(status="failed", error={"code": code or "drive_portaria_failed",
                                                     "retryable": error.status_code in {409, 507}})
            except (OSError, ValueError, RuntimeError):
                entry.update(status="failed", error={"code": "drive_local_failure", "retryable": True})
            if entry["status"] != "ingested":
                entry["updated_at"] = timestamp()
                with suppress(DriveError, StorageConflict):
                    with mutation(self.settings, catalog.project_id, hold_dependencies=False):
                        catalog.validate()
                        catalog.update_items([entry])
            progress()

        async def watch(tasks):
            while any(not task.done() for task in tasks):
                if execution.cancellation_pending():
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    return
                await asyncio.sleep(0.1)

        progress(force=True)
        async with self.api(catalog.project_id) as api:
            token = report_parent_resource_state.set(False)
            try:
                tasks = [asyncio.create_task(process(api, *spec, entry))
                         for spec, entry in zip(selected, entries, strict=True)]
            finally:
                report_parent_resource_state.reset(token)
            watcher = asyncio.create_task(watch(tasks))
            try:
                await asyncio.gather(*tasks)
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
                progress(force=True)
        failures = sum(item["status"] != "ingested" for item in entries)
        return {"outcome": "success" if not failures else "failed" if failures == len(entries) else "partial",
                "items": entries, "downloaded_bytes": sum(item["downloaded_bytes"] for item in entries)}

    async def _item(self, api, catalog, node, selection, destination, entry, phase, update, checkpoint):
        catalog.validate()
        role = selection.role
        limits = {"doc": DOC_LIMIT, "recipe": RECIPE_LIMIT}
        export_mime = node["export_mime_type"]
        expected = entry["bytes_expected"]
        cap = EXPORT_LIMIT if export_mime else limits.get(role)
        if cap is not None and self.settings.max_upload_mb > 0:
            cap = min(cap, self.settings.max_upload_mb * 1024**2)
        if cap is not None and expected is not None and expected > cap:
            raise DriveError("doc_retention_limit" if role == "doc" else "drive_file_limit", 413)
        if catalog.project.stat().st_dev != self.settings.m8_studio_data.resolve().stat().st_dev:
            raise DriveError("drive_staging_volume_mismatch", 409)
        keys = catalog.keys()
        meta = await api.file(node["drive_file_id"], keys)
        if not _expected_version(node, meta):
            raise DriveError("drive_content_changed", 409)
        if meta.get("trashed") or (meta.get("capabilities") or {}).get("canDownload") is False:
            raise DriveError("drive_permission_denied", 403)
        policy = await asyncio.to_thread(media_portaria.policy, self.settings)
        entry["policy"] = list(policy) if role not in limits else None
        publication = Publication(catalog, entry, destination, phase, checkpoint)
        if await disk_call(self._reuse, catalog, publication, node, entry):
            return
        checkpoint()
        target = ROLES[role]
        normalize = "off" if role in limits else selection.normalize
        with media_staging.stage_upload(self.settings, expected if expected is not None else (
                cap if export_mime else None)) as (directory, reserve):
            partial = directory / "source.part"
            large = not export_mime and (expected is None and role not in limits or
                                         expected is not None and expected >= LARGE_BLOB)
            try:
                async with self.download_slots.hold(large):
                    phase("downloading")
                    size, digest, transferred = await api.download(meta, keys, partial, export_mime,
                                                                  cap, reserve, update, checkpoint)
            except TimeoutError:
                raise DriveError("drive_download_timeout", 503, retryable=True) from None
            except DriveError as error:
                if role == "doc" and error.code == "drive_file_limit":
                    raise DriveError("doc_retention_limit", 413) from None
                raise
            phase("verifying")
            original_suffix = PurePosixPath(node["relative_path"]).suffix.lower()
            suffix = EXPORTS[node["mime_type"]][1] if export_mime else original_suffix
            ready = partial.rename(directory / ("source" + suffix))
            if role in limits:
                await disk_call(_validate_document, ready, role)
            checkpoint()
            await transfer.finalize_staged_upload(
                settings=self.settings, proj=catalog.project, dest=destination, target=target,
                project_id=catalog.project_id, tmp=ready, actual_sha=digest, total=size,
                overwrite=False, origin="google_drive", normalize=normalize,
                ref_resolution=selection.ref_resolution, scheduler=self.scheduler, cpu_pool=self.cpu_pool,
                mute_asset=False, allow_sdr_master_transcode=selection.allow_sdr_master_transcode,
                reserve=reserve, publication=publication, policy_snapshot=policy,
                provenance={"provider": "google_drive", "drive_file_id": node["drive_file_id"],
                            "drive_version": node["drive_version"], "ingestion_id": entry["ingestion_id"]},
            )
        entry["downloaded_bytes"] = transferred

    def _reuse(self, catalog, publication, node, entry):
        for old in reversed(catalog.load()["ingestions"]):
            if old["status"] != "ingested" or not _matching_source(node, old) or (
                old["assigned_role"], old["options"], old.get("policy")
            ) != (entry["assigned_role"], entry["options"], entry["policy"]):
                continue
            matched = verified_file(catalog.project, old)
            if not matched:
                continue
            path, fingerprint = matched
            with mutation(self.settings, catalog.project_id, hold_dependencies=False), transfer._identity_lock(self.settings, catalog.project):
                publication.checkpoint()
                publication.validate()
                try:
                    if file_fingerprint(path) != fingerprint:
                        continue
                except FileNotFoundError:
                    continue
                index = next((record for record in media_identity.load(catalog.project)
                              if record["stored_path"] == old["stored_path"] and record["role"] == old["assigned_role"]
                              and record["original_sha256"] == old["original_sha256"]
                              and record["stored_sha256"] == old["stored_sha256"]), None)
                if index is None:
                    continue
                if publication.destination != path and publication.destination.exists():
                    raise DriveError("destination_conflict", 409)
                normalized = publication.destination.with_suffix(path.suffix)
                if normalized != path and normalized.exists():
                    raise DriveError("destination_conflict", 409)
                publication.finish(transfer._receipt(index, catalog.project_id, ROLES[old["assigned_role"]], reused=True))
                return True
        return False
