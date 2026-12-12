"""Scan Drive metadata into a project-local tree."""

import asyncio
import hashlib
from collections import deque
from pathlib import PurePosixPath
from uuid import uuid4

from .drive_api import EXPORTS, FOLDER, NATIVE, SHORTCUT, TOKEN, DriveApi, DriveError, blob_size, parse_link, safe_segment
from .drive_catalog import Catalog, timestamp
from .storage_format import path_key

MAX_LINKS = 10
MAX_NODES = 2000
MAX_DEPTH = 12
SCAN_SECONDS = 30


def suggested(mime: str, name: str) -> tuple[str, str | None]:
    suffix = PurePosixPath(name).suffix.lower()
    if mime == FOLDER:
        return "folder", None
    if mime in EXPORTS:
        return "document", "doc"
    if mime.startswith(NATIVE):
        return "unsupported", None
    if mime.startswith("video/") or suffix in {".mov", ".mp4", ".mkv", ".webm", ".avi", ".m4v"}:
        return "video", "inbox"
    if mime.startswith("audio/") or suffix in {".wav", ".flac", ".ogg", ".m4a", ".mp3", ".aac", ".opus"}:
        return "audio", "inbox"
    if mime.startswith("image/") and mime != "image/svg+xml" or suffix in {".jpg", ".png", ".webp", ".jpeg"}:
        return "image", "asset"
    if suffix in {".pdf", ".docx", ".pptx", ".xlsx", ".txt", ".md", ".csv"}:
        return "document", "doc"
    if suffix == ".json":
        return "recipe", "recipe"
    return "other", None


def node_id(parent: str, file_id: str) -> str:
    return hashlib.sha256(f"{parent}/{file_id}".encode()).hexdigest()[:24]


def identifier(item: dict) -> str:
    value = item.get("id", "")
    if not isinstance(value, str) or not TOKEN.fullmatch(value):
        raise DriveError("drive_metadata_invalid", 502)
    return value


async def _branch(api: DriveApi, root_id: str, scan_id: str, keys: dict, nodes: list, limit: int) -> bool:
    root = await api.file(root_id, keys)
    pending = deque([(root, None, "", 0, frozenset())])
    visited, paths = set(), set()
    complete = True
    while pending:
        if len(nodes) >= limit:
            return False
        item, parent, prefix, depth, ancestry = pending.popleft()
        original_id = identifier(item)
        identity = node_id(parent or root_id, original_id)
        if identity in visited:
            continue
        visited.add(identity)
        display_name = str(item.get("name") or original_id)[:1024]
        name = safe_segment(display_name, original_id)
        occurrence_path = prefix + name
        if path_key(occurrence_path) in paths:
            path = PurePosixPath(name)
            name = f"{path.stem}~{identity}{path.suffix}"
            occurrence_path = prefix + name
        paths.add(path_key(occurrence_path))

        if item.get("resourceKey") and isinstance(item["resourceKey"], str) and TOKEN.fullmatch(item["resourceKey"]):
            keys[original_id] = item["resourceKey"]
        shortcut = item.get("mimeType") == SHORTCUT
        issue = None
        if shortcut:
            target = item.get("shortcutDetails") or {}
            target_id = target.get("targetId")
            if not isinstance(target_id, str) or not TOKEN.fullmatch(target_id):
                issue = "drive_shortcut_unavailable"
            elif target.get("targetMimeType") == FOLDER:
                issue = "drive_shortcut_folder"
            else:
                target_key = target.get("targetResourceKey")
                if isinstance(target_key, str) and TOKEN.fullmatch(target_key):
                    keys[target_id] = target_key
                try:
                    item = await api.file(target_id, keys)
                except DriveError:
                    issue = "drive_shortcut_unavailable"

        file_id = identifier(item)
        mime = str(item.get("mimeType") or "application/octet-stream")
        category, role = suggested(mime, display_name)
        if mime.startswith(NATIVE) and mime not in EXPORTS and mime not in {FOLDER, SHORTCUT}:
            issue = "unsupported_workspace_type"
        if item.get("trashed") or (item.get("capabilities") or {}).get("canDownload") is False and mime != FOLDER:
            issue = "drive_permission_denied"
        if shortcut and mime == FOLDER:
            issue = "drive_shortcut_folder"
        if mime == FOLDER and file_id in ancestry:
            issue, complete = "drive_scan_cycle", False
        node = {
            "node_id": identity, "parent_node_id": parent, "source_id": root_id, "scan_id": scan_id,
            "drive_file_id": file_id, "name": display_name, "relative_path": occurrence_path, "mime_type": mime,
            "size_bytes": blob_size(item), "md5_checksum": item.get("md5Checksum"),
            "drive_version": item.get("version"), "head_revision_id": item.get("headRevisionId"),
            "modified_time": item.get("modifiedTime"), "suggested_category": category, "suggested_role": role,
            "export_mime_type": EXPORTS.get(mime, (None, None))[0],
            "selectable": issue is None and mime not in {FOLDER, SHORTCUT},
            "discovery_status": "discovered", "availability": "present", "reason": issue,
        }
        if shortcut:
            node["shortcut_id"] = original_id
        nodes.append(node)
        if mime != FOLDER or issue:
            continue
        if depth >= MAX_DEPTH:
            complete = False
            continue
        try:
            async for page in api.children(file_id, keys):
                complete &= not bool(page.get("incompleteSearch"))
                children = page.get("files", [])
                if not isinstance(children, list) or any(not isinstance(child, dict) for child in children):
                    raise DriveError("drive_metadata_invalid", 502)
                remaining = limit - len(nodes) - len(pending)
                if len(children) > remaining:
                    complete = False
                pending.extend((child, identity, occurrence_path + "/", depth + 1, ancestry | {file_id})
                               for child in children[:max(0, remaining)])
                if len(nodes) + len(pending) >= limit and page.get("nextPageToken"):
                    complete = False
                    break
        except DriveError as error:
            complete = False
            node["reason"] = error.code
    return complete


async def scan(api: DriveApi, catalog: Catalog, urls: list[str] | None):
    prior = catalog.load()
    if urls is None:
        urls = [source["url"] for source in prior["sources"]]
    if not urls:
        raise DriveError("drive_links_required", 422)
    if len(urls) > MAX_LINKS:
        raise DriveError("drive_scan_link_limit", 413)
    links = {link.file_id: link for link in map(parse_link, urls)}
    keys = catalog.keys()
    scan_id = uuid4().hex
    nodes, sources = [], []
    deadline = asyncio.get_running_loop().time() + SCAN_SECONDS
    for root_id, link in links.items():
        if link.resource_key:
            keys[root_id] = link.resource_key
        complete, error = False, None
        try:
            async with asyncio.timeout_at(deadline):
                complete = await _branch(api, root_id, scan_id, keys, nodes, MAX_NODES)
        except TimeoutError:
            error = "drive_scan_timeout"
        except DriveError as exc:
            error = exc.code
        sources.append({"source_id": root_id, "provider": "google_drive", "url": link.url,
                        "root_drive_id": root_id, "has_resource_key": root_id in keys, "last_scan_id": scan_id,
                        "last_scan_at": timestamp(), "scan_status": "complete" if complete else "partial",
                        "error": error})
    with catalog.update():
        state = catalog.load()
        prior_scans = {s["source_id"]: s["last_scan_id"] for s in prior["sources"]}
        for source in state["sources"]:
            if source["source_id"] in links and source["last_scan_id"] != prior_scans.get(source["source_id"]):
                raise DriveError("drive_scan_stale", 409)
        latest_keys = catalog.keys()
        catalog.save_keys({**latest_keys, **keys})
        complete_roots = {source["source_id"] for source in sources if source["scan_status"] == "complete"}
        seen = {node["node_id"] for node in nodes}
        previous = [node for node in state["nodes"] if node["node_id"] not in seen]
        for node in previous:
            if node["source_id"] in complete_roots:
                node.update(availability="unavailable", selectable=False)
        state["nodes"] = [*previous, *nodes]
        state["sources"] = [s for s in state["sources"] if s["source_id"] not in links] + sources
        state["last_scan_id"] = scan_id
        catalog.save(state)
    return scan_id
