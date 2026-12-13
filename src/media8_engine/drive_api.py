"""Read-only access to Google Drive v3."""

import asyncio
import hashlib
import json
import random
import re
import unicodedata
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import HTTPException
from pydantic import SecretStr

from .config import Settings
from .storage_format import StorageIntegrityError, path_key

FOLDER = "application/vnd.google-apps.folder"
SHORTCUT = "application/vnd.google-apps.shortcut"
NATIVE = "application/vnd.google-apps."
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EXPORTS = {
    NATIVE + "document": ("application/pdf", ".pdf"),
    NATIVE + "presentation": ("application/pdf", ".pdf"),
    NATIVE + "spreadsheet": (XLSX, ".xlsx"),
}
EXPORT_LIMIT = 10_000_000
LARGE_BLOB = 500_000_000
FIELDS = (
    "id,name,mimeType,size,md5Checksum,sha256Checksum,version,modifiedTime,headRevisionId,driveId,resourceKey,"
    "trashed,capabilities(canDownload),shortcutDetails(targetId,targetMimeType,targetResourceKey)"
)
TOKEN = re.compile(r"[A-Za-z0-9_-]{1,256}")
RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")
CHUNK = 1024**2


class DriveError(HTTPException):
    def __init__(self, code: str, status: int = 422, *, retryable: bool = False, retry_after: float = 0):
        super().__init__(status, {"code": code, "retryable": retryable})
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after


@dataclass(frozen=True)
class DriveSettings:
    api_key: SecretStr

    @property
    def configured(self) -> bool:
        return bool(self.api_key.get_secret_value())


class DriveSettingsProvider(Protocol):
    def resolve(self, project_id: str) -> DriveSettings: ...


class DriveAuthProvider(Protocol):
    def headers(self, settings: DriveSettings) -> dict[str, str]: ...


class EnvDriveSettingsProvider:
    def __init__(self, settings: Settings):
        self.settings = settings

    def resolve(self, project_id: str) -> DriveSettings:
        from dotenv import dotenv_values

        path = self.settings.google_drive_env_file
        if path is not None:
            try:
                with path.open(encoding="utf-8-sig") as source:
                    # An explicitly mounted file is authoritative, including key removal.
                    # Parse only the requested variable without interpolating the rest.
                    from dotenv.parser import parse_stream

                    value = next((item.value for item in parse_stream(source)
                                  if item.key == "GOOGLE_DRIVE_API_KEY"), None)
            except OSError:
                value = None
        else:
            value = dotenv_values(".env", encoding="utf-8-sig", interpolate=False).get(
                "GOOGLE_DRIVE_API_KEY", self.settings.google_drive_api_key.get_secret_value()
            )
        return DriveSettings(SecretStr((value or "").strip()))


class ApiKeyDriveAuthProvider:
    def headers(self, settings: DriveSettings) -> dict[str, str]:
        if not settings.configured:
            raise DriveError("drive_not_configured", 503)
        key = settings.api_key.get_secret_value()
        if not TOKEN.fullmatch(key):
            raise DriveError("drive_key_rejected", 503)
        return {"x-goog-api-key": key}


@dataclass(frozen=True)
class DriveLink:
    file_id: str
    resource_key: str | None

    @property
    def url(self) -> str:
        return f"https://drive.google.com/open?id={self.file_id}"


def parse_link(raw: str) -> DriveLink:
    try:
        if len(raw) > 4096 or any(ord(c) < 32 for c in raw):
            raise ValueError
        url = urlsplit(raw.strip())
        if url.scheme != "https" or url.netloc.lower() not in {"drive.google.com", "docs.google.com"}:
            raise ValueError
        query = parse_qs(url.query, keep_blank_values=True, max_num_fields=40)
        keys = [v for k, values in query.items() if k.lower() == "resourcekey" for v in values]
        if len(set(keys)) > 1 or (keys and not TOKEN.fullmatch(keys[0])):
            raise ValueError
        ids = query.get("id", [])
        if len(set(ids)) > 1:
            raise ValueError
        if url.hostname == "drive.google.com":
            match = re.fullmatch(r"/(?:file/d/|(?:drive/(?:u/\d+/)?)?folders/)([^/]+)(?:/.*)?", url.path)
            candidates = [match[1]] if match else ids if url.path in {"/open", "/uc"} else []
        else:
            match = re.fullmatch(r"/(?:document|presentation|spreadsheets)/(?:u/\d+/)?d/([^/]+)(?:/.*)?", url.path)
            candidates = [match[1]] if match else []
        if not candidates or not TOKEN.fullmatch(candidates[0]) or (ids and ids[0] != candidates[0]):
            raise ValueError
        return DriveLink(candidates[0], keys[0] if keys else None)
    except ValueError:
        raise DriveError("drive_link_invalid", 400) from None


def guide_legacy(url: str, intent: str, project_id: str | None) -> None:
    if intent != "inspect" and not (intent in {"save_inbox", "save_asset", "save_reference"} and project_id):
        return
    try:
        parse_link(url)
    except DriveError:
        return
    raise HTTPException(422, {"code": "drive_scan_required", "tool": "m8_drive_scan",
                              "route": "/v1/projects/{project_id}/drive/scan", "command": "drive-scan"})


def safe_segment(name: str, file_id: str) -> str:
    name = unicodedata.normalize("NFC", name)
    stem = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", name).strip(" .")
    stem = stem[:100].rstrip(" .")
    try:
        path_key(stem)
    except StorageIntegrityError:
        stem = "_" + stem
    return stem if stem.strip("_") else "drive-" + hashlib.sha256(file_id.encode()).hexdigest()[:12]


def content_marker(item: dict) -> tuple:
    return tuple(item.get(key) for key in ("mimeType", "version", "headRevisionId", "md5Checksum", "sha256Checksum", "size"))


async def disk_call(fn, *args):
    task = asyncio.create_task(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.shield(task)
        raise


def blob_size(item: dict) -> int | None:
    raw = str(item.get("size", ""))
    return int(raw) if len(raw) <= 19 and re.fullmatch(r"[0-9]+", raw) else None


async def backoff(attempt: int, error: DriveError) -> None:
    await asyncio.sleep(max(error.retry_after, min(8, 0.25 * 2**attempt) * random.uniform(0.5, 1.5)))


async def _http_error(response: httpx.Response, export: bool = False) -> DriveError:
    status = response.status_code
    reasons = set()
    try:
        body = bytearray()
        async for chunk in response.aiter_bytes(4096):
            body.extend(chunk)
            if len(body) > 65536:
                break
        error = json.loads(body)["error"]
        reasons = {item.get("reason") for key in ("errors", "details") for item in error.get(key, [])}
    except (ValueError, KeyError, TypeError, AttributeError, httpx.HTTPError):
        pass
    if "exportSizeLimitExceeded" in reasons:
        return DriveError("export_size_limit", 413)
    if reasons & {"API_KEY_INVALID", "API_KEY_SERVICE_BLOCKED", "API_KEY_IP_ADDRESS_BLOCKED",
                  "keyInvalid", "accessNotConfigured", "SERVICE_DISABLED"}:
        return DriveError("drive_key_rejected", 503)
    if reasons & {"downloadQuotaExceeded", "dailyLimitExceeded", "quotaExceeded"}:
        return DriveError("drive_quota_exhausted", 503)
    if status == 429 or reasons & {"rateLimitExceeded", "userRateLimitExceeded"} or status in {500, 502, 503, 504}:
        after = response.headers.get("Retry-After", "")
        delay = min(30, int(after)) if after.isascii() and after.isdigit() and len(after) <= 8 else 0
        return DriveError("drive_rate_limited" if status in {403, 429} else "drive_unavailable",
                          503, retryable=True, retry_after=delay)
    if export and (status == 401 or (status == 403 and reasons & {
        "authError", "insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT", "forbidden"
    })):
        return DriveError("drive_export_auth_required", 403)
    if status in {401, 403}:
        return DriveError("drive_permission_denied", 403)
    if status == 404:
        return DriveError("drive_source_unavailable", 404)
    return DriveError("drive_upstream_response", 502)


class DriveApi:
    def __init__(self, client: httpx.AsyncClient, headers: dict[str, str], page_size: int = 100):
        self.client = client
        self.headers = headers
        self.page_size = page_size

    @asynccontextmanager
    async def stream(self, path: str, params: dict, keys: dict, extra: dict | None = None):
        headers = {**self.headers, "Accept-Encoding": "identity", **(extra or {})}
        pairs = [f"{file_id}/{key}" for file_id, key in keys.items()
                 if TOKEN.fullmatch(file_id) and key and TOKEN.fullmatch(key)]
        if pairs:
            headers["X-Goog-Drive-Resource-Keys"] = ",".join(pairs)
        try:
            async with self.client.stream(
                "GET", "https://www.googleapis.com/drive/v3/" + path,
                params=params, headers=headers, follow_redirects=False,
            ) as response:
                yield response
        except (httpx.TransportError, httpx.StreamError):
            raise DriveError("drive_network_error", 503, retryable=True) from None

    async def metadata(self, path: str, params: dict, keys: dict) -> dict:
        for attempt in range(4):
            try:
                async with self.stream(path, params, keys) as response:
                    if not response.is_success:
                        raise await _http_error(response)
                    body = bytearray()
                    async for chunk in response.aiter_bytes(65536):
                        body.extend(chunk)
                        if len(body) > 4 * 1024**2:
                            raise DriveError("drive_metadata_limit", 502)
                    result = json.loads(body)
                    if not isinstance(result, dict):
                        raise ValueError
                    return result
            except (ValueError, UnicodeError):
                raise DriveError("drive_metadata_invalid", 502) from None
            except DriveError as error:
                if not error.retryable or attempt == 3:
                    raise
                await backoff(attempt, error)
        raise AssertionError("retry loop exhausted")

    async def file(self, file_id: str, keys: dict) -> dict:
        if not TOKEN.fullmatch(file_id):
            raise DriveError("drive_metadata_invalid", 502)
        return await self.metadata("files/" + file_id, {"supportsAllDrives": "true", "fields": FIELDS},
                                   {file_id: keys.get(file_id)})

    async def children(self, file_id: str, keys: dict):
        params = {
            "q": f"'{file_id}' in parents and trashed = false", "spaces": "drive", "pageSize": self.page_size,
            "supportsAllDrives": "true", "includeItemsFromAllDrives": "true",
            "fields": f"nextPageToken,incompleteSearch,files({FIELDS})",
        }
        seen = set()
        for _ in range(100):
            page = await self.metadata("files", params, {file_id: keys.get(file_id)})
            yield page
            token = page.get("nextPageToken")
            if not token:
                return
            if not isinstance(token, str) or token in seen:
                break
            seen.add(token)
            params["pageToken"] = token
        raise DriveError("drive_scan_page_limit")

    async def download(self, meta: dict, keys: dict, partial: Path, export_mime: str | None,
                       limit: int | None, reserve, update, checkpoint) -> tuple[int, str, int]:
        file_id = meta["id"]
        path = "files/" + file_id + ("/export" if export_mime else "")
        params = {"mimeType": export_mime} if export_mime else {"alt": "media", "supportsAllDrives": "true"}
        expected = None if export_mime else blob_size(meta)
        expected_md5 = None if export_mime else meta.get("md5Checksum")
        expected_sha = None if export_mime else meta.get("sha256Checksum")
        total = transferred = 0
        sha, md5 = hashlib.sha256(), hashlib.md5(usedforsecurity=False)
        for attempt in range(4):
            checkpoint()
            try:
                if attempt:
                    latest = await self.file(file_id, keys)
                    if content_marker(latest) != content_marker(meta):
                        raise DriveError("drive_content_changed", 409)
                # Without a pinned revision/version or content digest, restart the blob.
                resumable = not export_mime and any(meta.get(k) for k in ("version", "md5Checksum", "headRevisionId"))
                offset = total if resumable else 0
                headers = {"Range": f"bytes={offset}-"} if offset else {}
                async with self.stream(path, params, {file_id: keys.get(file_id)}, headers) as response:
                    if response.status_code == 416 and offset:
                        total_match = re.fullmatch(r"bytes \*/(\d+)", response.headers.get("Content-Range", ""))
                        if expected == total and total_match and int(total_match[1]) == total:
                            break
                        total = 0
                        raise DriveError("drive_range_invalid", 502, retryable=True)
                    if response.status_code not in {200, 206}:
                        raise await _http_error(response, export=bool(export_mime))
                    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        raise DriveError("drive_encoding_invalid", 502)
                    if response.headers.get("Content-Type", "").partition(";")[0].lower() == "text/html":
                        raise DriveError("drive_unexpected_content", 502)
                    if response.status_code == 206:
                        match = RANGE.fullmatch(response.headers.get("Content-Range", ""))
                        if not offset or not match:
                            raise DriveError("drive_range_invalid", 502)
                        start, end, length = map(int, match.groups())
                        if start != offset or end != length - 1 or (expected is not None and expected != length):
                            raise DriveError("drive_range_invalid", 502)
                        if limit is not None and length > limit:
                            raise DriveError("drive_file_limit", 413)
                    else:
                        total = 0
                        sha, md5 = hashlib.sha256(), hashlib.md5(usedforsecurity=False)
                    with partial.open("ab" if total else "wb") as dest:
                        async for chunk in response.aiter_bytes(CHUNK):
                            checkpoint()
                            if limit is not None and total + len(chunk) > limit:
                                raise DriveError("export_size_limit" if export_mime else "drive_file_limit", 413)
                            await disk_call(reserve, max(len(chunk), (expected or 0) - total))
                            await disk_call(dest.write, chunk)
                            sha.update(chunk)
                            md5.update(chunk)
                            total += len(chunk)
                            transferred += len(chunk)
                            update(total, transferred)
                    if expected is not None and total != expected:
                        raise DriveError("drive_size_mismatch", 502, retryable=total < expected)
                    break
            except DriveError as error:
                if not error.retryable or attempt == 3:
                    raise
                await backoff(attempt, error)
        if expected_md5 and md5.hexdigest() != expected_md5.lower():
            raise DriveError("drive_checksum_mismatch", 502)
        if expected_sha and sha.hexdigest() != expected_sha.lower():
            raise DriveError("drive_checksum_mismatch", 502)
        if not total:
            raise DriveError("drive_empty_content")
        latest = await self.file(file_id, keys)
        if content_marker(latest) != content_marker(meta):
            raise DriveError("drive_content_changed", 409)
        await disk_call(reserve, 0)
        return total, sha.hexdigest(), transferred
