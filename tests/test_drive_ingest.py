import asyncio
import hashlib
import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from media8_engine import api as engine_api
from media8_engine import drive_api, drive_catalog, drive_ingest, storage_format, storage_manager, wave_cutter
from media8_engine.config import Settings
from test_storage_s3 import FakeS3Client

LINK = "https://drive.google.com/drive/u/0/folders/root?resourcekey=fixture-resource"
PDF = b"%PDF-1.7\nexample"
JSON = b'{"project":"fixture"}'
GOOGLE_DOC = "application/vnd.google-apps.document"


def metadata(file_id, name, mime, content=None):
    result = {"id": file_id, "name": name, "mimeType": mime, "version": "12"}
    if content is not None:
        result.update(size=str(len(content)), md5Checksum=hashlib.md5(content).hexdigest(),
                      sha256Checksum=hashlib.sha256(content).hexdigest())
    return result


class Upstream:
    def __init__(self):
        self.calls = []
        self.files = {
            "root": metadata("root", "Drive folder", drive_api.FOLDER),
            "sub": metadata("sub", "Footage", drive_api.FOLDER),
            "pdf": metadata("pdf", "Brief.pdf", "application/pdf", PDF),
            "recipe": metadata("recipe", "source.json", "application/json", JSON),
            "workspace": metadata("workspace", "Slides with fonts", GOOGLE_DOC),
            "shortcut": {**metadata("shortcut", "Copy of Brief.pdf", drive_api.SHORTCUT),
                         "shortcutDetails": {"targetId": "pdf", "targetMimeType": "application/pdf",
                                             "targetResourceKey": "target-resource"}},
        }
        self.contents = {"pdf": PDF, "recipe": JSON}
        self.failures = {}
        self.export_failure = None

    async def __call__(self, request):
        assert request.method == "GET"
        assert request.headers["x-goog-api-key"] == "fixture-key"
        assert "fixture-key" not in str(request.url)
        self.calls.append(request)
        path = request.url.path
        if path.endswith("/files"):
            if request.url.params["q"].startswith("'sub'"):
                return httpx.Response(200, json={"files": [self.files["recipe"]]})
            assert request.headers["x-goog-drive-resource-keys"] == "root/fixture-resource"
            assert request.url.params["supportsAllDrives"] == request.url.params["includeItemsFromAllDrives"] == "true"
            if not request.url.params.get("pageToken"):
                return httpx.Response(200, json={"files": [], "nextPageToken": "more"})
            return httpx.Response(200, json={"files": [value for key, value in self.files.items()
                                                      if key not in {"root", "recipe"}]})
        if path.endswith("/export"):
            assert "Range" not in request.headers
            assert request.url.params["mimeType"] == "application/pdf"
            return self.export_failure or httpx.Response(200, content=PDF)
        key = path.rsplit("/", 1)[-1]
        if request.url.params.get("alt") == "media":
            failure = self.failures.get(key)
            return failure if failure is not None else httpx.Response(200, content=self.contents[key])
        if key == "pdf":
            assert request.headers["x-goog-drive-resource-keys"] == "pdf/target-resource"
        return httpx.Response(200, json=self.files[key])

    def media(self):
        return [request for request in self.calls if request.url.params.get("alt") or request.url.path.endswith("/export")]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    upstream = Upstream()
    config_file = tmp_path / "drive.env"
    config_file.write_text("GOOGLE_DRIVE_API_KEY=fixture-key\n")
    cfg = Settings(_env_file=None, m8_studio_data=tmp_path / "studio", jobs_dir=tmp_path / "jobs",
                   state_dir=tmp_path / "state", ingest_tmp_dir=tmp_path / "temp",
                   google_drive_env_file=config_file, storage_backend="s3",
                   media_portaria_min_free_mb=0)
    fake = FakeS3Client()
    monkeypatch.setattr(storage_manager, "_create_s3_client", lambda _: fake)
    project = wave_cutter.init_project_skeleton(cfg, "test")
    monkeypatch.setattr(engine_api, "DriveIngestion", lambda *args: drive_ingest.DriveIngestion(
        *args, transport=httpx.MockTransport(upstream)))
    with TestClient(engine_api.create_app(cfg)) as client:
        yield client, cfg, project, upstream, config_file


def finished(client, ticket):
    assert ticket.status_code == 202, ticket.text
    url = ticket.json()["status_url"]
    for _ in range(300):
        job = client.get(url).json()
        if job["status"] in {"completed", "cancelled", "failed"}:
            return job
        time.sleep(0.02)
    pytest.fail("job not terminal")


def scan(client):
    response = client.post("/v1/projects/test/drive/scan", json={"links": [LINK]})
    assert response.status_code == 200, response.text
    return response.json()


def submit(client, scanned, *items, **options):
    return client.post("/v1/projects/test/drive/ingest",
                       json={"scan_id": scanned["scan_id"], "items": list(items), **options})


def test_scan_rest_zero_media_and_hot_reload(lab):
    client, _, project, upstream, config = lab
    assert client.get("/health").json()["google_drive"] == {"configured": True}
    result = scan(client)
    assert result["complete"] and not upstream.media()
    assert {i["relative_path"] for i in result["nodes"]} >= {"Drive folder/Footage/source.json", "Drive folder/Brief.pdf"}
    assert "fixture-resource" not in (project / drive_catalog.CATALOG).read_text()
    assert "fixture-key" not in (project / drive_catalog.CATALOG).read_text()
    assert any(i.get("shortcut_id") and i["drive_file_id"] == "pdf" for i in result["nodes"])
    page = client.get("/v1/projects/test/drive/sources", params={"limit": 2}).json()
    assert page["next_cursor"]
    assert client.get("/v1/projects/test/drive/sources", params={"cursor": page["next_cursor"]}).status_code == 200
    config.write_text("# removed\n")
    assert client.get("/health").json()["google_drive"] == {"configured": False}
    denied = client.post("/v1/projects/test/drive/scan", json={"links": [LINK]})
    assert denied.json()["detail"]["code"] == "drive_not_configured"


def test_selective_reuse_archive_and_idempotency(lab):
    client, cfg, project, upstream, _ = lab
    result = scan(client)
    items = ({"drive_file_id": "pdf", "role": "doc"}, {"drive_file_id": "recipe", "role": "recipe"})
    done = finished(client, submit(client, result, *items, request_id="first"))
    assert done["status"] == "completed", done
    receipts = done["result"]["items"]
    assert all(item["status"] == "ingested" for item in receipts), receipts
    assert receipts[0]["stored_path"] == "recipe/docs/Drive folder/Brief.pdf"
    assert receipts[1]["stored_path"] == "recipe/imports/Drive folder/Footage/source.json"
    assert len(upstream.media()) == 2
    again = submit(client, result, *items, request_id="first")
    assert again.json()["job_id"] == done["job_id"]
    conflict = submit(client, result, items[0], request_id="first")
    assert conflict.status_code == 409
    assert [p["rel_path"] for p in client.get("/v1/projects/test/files?scope=recipe").json()["files"] if
            p["rel_path"] == drive_catalog.CATALOG]
    storage_manager.transition_tier(cfg, "test", "WARM")
    assert client.get("/v1/projects/test/files").status_code == 404
    storage_manager.transition_tier(cfg, "test", "HOT")
    again = finished(client, submit(client, result, *items))
    assert again["result"]["downloaded_bytes"] == 0
    assert all(item["reused"] for item in again["result"]["items"])
    assert len(upstream.media()) == 2
    storage_manager.transition_tier(cfg, "test", "COLD", keep_renders_in_cold=False)
    storage_manager.transition_tier(cfg, "test", "HOT")
    assert (project / receipts[0]["stored_path"]).read_bytes() == PDF
    assert (project / drive_catalog.CATALOG).is_file()


def test_workspace_export_auth_and_retry_only_failed(lab):
    client, _, _, upstream, _ = lab
    result = scan(client)
    upstream.export_failure = httpx.Response(403, json={"error": {"errors": [{"reason": "insufficientPermissions"}],
                                                                 "message": "fixture-key"}})
    selection = {"drive_file_id": "workspace", "role": "doc"}
    job = finished(client, submit(client, result, {"drive_file_id": "pdf", "role": "doc"}, selection))
    items = job["result"]["items"]
    assert job["result"]["outcome"] == "partial" and items[0]["status"] == "ingested"
    assert items[1]["error"]["code"] == "drive_export_auth_required"
    assert "fixture-key" not in json.dumps(job)
    upstream.export_failure = None
    retry = finished(client, submit(client, result, selection))["result"]["items"]
    assert retry[0]["mime_type"] == GOOGLE_DOC and retry[0]["export_mime_type"] == "application/pdf"
    assert retry[0]["status"] == "ingested" and retry[0]["stored_path"].endswith(".pdf")
    assert [req.url.path for req in upstream.media()].count("/drive/v3/files/pdf") == 1


@pytest.mark.parametrize("name", ["../file.pdf", "CON.pdf", "source_links.json", "hidden:ads.pdf"])
def test_invalid_destinations_are_rejected_before_download(lab, name):
    client, _, _, upstream, _ = lab
    result = scan(client)
    denied = submit(client, result, {"drive_file_id": "pdf", "role": "doc", "target_name": name})
    assert denied.status_code in {400, 403, 409, 422}
    assert not upstream.media()


def test_caps_and_dependencies(lab, monkeypatch):
    client, _, project, upstream, _ = lab
    result = scan(client)
    monkeypatch.setattr(drive_ingest, "DOC_LIMIT", 1)
    monkeypatch.setattr(drive_ingest, "RECIPE_LIMIT", 1)
    items = ({"drive_file_id": "pdf", "role": "doc"}, {"drive_file_id": "recipe", "role": "recipe"})
    receipts = finished(client, submit(client, result, *items))["result"]["items"]
    assert receipts[0]["status"] == "skipped" and receipts[0]["error"]["code"] == "doc_retention_limit"
    assert receipts[1]["error"]["code"] == "drive_file_limit"
    assert not upstream.media()
    path = project / "recipe/imports/remote.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"note":"../foreign/inbox/clip.mp4"}')
    assert storage_format.dependencies(project, storage_format.inventory(project)["entries"])["inbox_projects"] == []


@pytest.mark.parametrize(("size_gib", "free_gib"), [(15, 50), (30, 50), (30, 20)])
def test_large_drive_media_only_checks_disk(lab, monkeypatch, size_gib, free_gib):
    from collections import namedtuple
    from media8_engine import media_staging

    client, cfg, project, upstream, _ = lab
    cfg.max_upload_mb = 1
    size = size_gib * 1024**3
    upstream.files["master"] = {**metadata("master", "Master.mov", "video/quicktime"), "size": str(size)}
    usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(media_staging.shutil, "disk_usage",
                        lambda _: usage(100 * 1024**3, (100 - free_gib) * 1024**3, free_gib * 1024**3))
    sample = b"fixture media"
    calls = []

    async def download(_self, meta, keys, partial, export_mime, limit, reserve, update, checkpoint):
        assert drive_api.blob_size(meta) == size
        assert limit is None
        calls.append(size)
        reserve(size)
        partial.write_bytes(sample)
        return len(sample), hashlib.sha256(sample).hexdigest(), len(sample)

    monkeypatch.setattr(drive_api.DriveApi, "download", download)
    item = {"drive_file_id": "master", "role": "inbox", "normalize": "off"}
    result = finished(client, submit(client, scan(client), item))["result"]["items"][0]
    if free_gib > size_gib:
        assert calls == [size]
        assert result["status"] == "ingested"
        assert (project / result["stored_path"]).read_bytes() == sample
    else:
        assert calls == []
        assert result["error"]["code"] == "drive_insufficient_storage"

def test_aggregate_doc_cap_serializes_publication(lab, monkeypatch):
    client, _, _, upstream, _ = lab
    upstream.files["second"] = metadata("second", "Second.pdf", "application/pdf", PDF + b"2")
    upstream.contents["second"] = PDF + b"2"
    monkeypatch.setattr(drive_catalog, "DOC_TOTAL", len(PDF) + 1)
    result = scan(client)
    job = finished(client, submit(client, result, {"drive_file_id": "pdf", "role": "doc"},
                                   {"drive_file_id": "second", "role": "doc"}))
    assert sorted(i["status"] for i in job["result"]["items"]) == ["ingested", "skipped"]
    skipped = next(i for i in job["result"]["items"] if i["status"] == "skipped")
    assert skipped["error"]["code"] == "doc_retention_limit" and skipped["stored_path"] is None


def test_running_cancel_closes_response_and_reclaims_stage(lab, monkeypatch):
    client, cfg, project, upstream, _ = lab
    monkeypatch.setattr(drive_api, "CHUNK", 2)
    streaming, closed = threading.Event(), threading.Event()

    class WaitingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield PDF[:2]
            streaming.set()
            await asyncio.sleep(60)

        async def aclose(self):
            closed.set()

    upstream.failures["pdf"] = httpx.Response(200, stream=WaitingStream())
    result = scan(client)
    ticket = submit(client, result, {"drive_file_id": "pdf", "role": "doc"})
    assert ticket.status_code == 202 and streaming.wait(timeout=5)
    # An exclusive fence can be acquired while a Drive stream is waiting.
    with storage_manager.fence(cfg.state_dir, "project:test"):
        assert list((cfg.m8_studio_data / ".media-portaria").rglob("*.part"))
    assert client.post(f"/v1/jobs/{ticket.json()['job_id']}/cancel").status_code == 200
    job = finished(client, ticket)
    assert job["status"] == "cancelled" and closed.is_set()
    assert not list((cfg.m8_studio_data / ".media-portaria").rglob("*.part"))
    assert not list((project / "recipe").rglob("*.pdf"))
    assert job["progress"]["items"][0]["status"] == "cancelled"


def test_overlapping_requests_share_a_single_payload(lab):
    client, _, _, upstream, _ = lab
    result = scan(client)
    selection = {"drive_file_id": "pdf", "role": "doc"}
    tickets = [submit(client, result, selection), submit(client, result, selection)]
    jobs = [finished(client, ticket) for ticket in tickets]
    assert sorted(job["result"]["downloaded_bytes"] for job in jobs) == [0, len(PDF)]
    assert len(upstream.media()) == 1


def test_intent_recovers_after_file_publication(lab, monkeypatch):
    client, cfg, project, _, _ = lab
    result = scan(client)
    finish = drive_catalog.Publication.finish

    def interrupt(self, receipt):
        raise OSError("simulated interruption after index")

    monkeypatch.setattr(drive_catalog.Publication, "finish", interrupt)
    job = finished(client, submit(client, result, {"drive_file_id": "pdf", "role": "doc"}))
    assert job["result"]["items"][0]["status"] == "failed"
    catalog = drive_catalog.Catalog(cfg, project)
    assert len(list(catalog.pending_intents())) == 1
    monkeypatch.setattr(drive_catalog.Publication, "finish", finish)
    response = client.get("/v1/projects/test/drive/sources").json()
    pdf = next(i for i in response["nodes"] if i["drive_file_id"] == "pdf")
    assert pdf["already_ingested"] and pdf["ingestions"][0]["status"] == "ingested"
    assert not list(catalog.pending_intents())


def test_legacy_refuses_before_http(lab):
    client, _, _, upstream, _ = lab
    for route in ("ingest-url", "ingest/url"):
        response = client.post("/v1/" + route, params={"async_job": "true"}, json={"url": LINK, "intent": "inspect"})
        assert response.status_code == 422 and response.json()["detail"]["code"] == "drive_scan_required"
    assert not upstream.calls


@pytest.mark.parametrize("url", [
    "https://drive.google.com.evil.test/file/d/a/view",
    "http://drive.google.com/uc?id=a",
    "https://drive.google.com@evil.test/open?id=a",
    "https://drive.google.com/open?id=a&id=b",
    "https://drive.google.com/uc?id=a&resourcekey=x&resourceKey=y",
    "https://drive.google.com/file/d/..",
])
def test_parser_rejects_impostors(url):
    with pytest.raises(drive_api.DriveError) as error:
        drive_api.parse_link(url)
    assert error.value.detail["code"] == "drive_link_invalid"


@pytest.mark.parametrize("url", [
    "https://drive.google.com/file/d/a/view",
    "https://drive.google.com/uc?id=a",
    "https://docs.google.com/spreadsheets/d/a/edit",
    "https://drive.google.com/open?id=a",
])
def test_parser_accepts_known_share_shapes(url):
    assert drive_api.parse_link(url).file_id == "a"


class Interruption(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"ab"
        raise httpx.ReadError("body interrupted")


@pytest.mark.parametrize("return_status", [206, 200, 416])
def test_range_resume(tmp_path, monkeypatch, return_status):
    monkeypatch.setattr(drive_api, "CHUNK", 2)
    monkeypatch.setattr(drive_api, "backoff", lambda *_: asyncio.sleep(0))
    content = b"ab" if return_status == 416 else b"abcd"
    meta = metadata("blob", "blob.mov", "video/quicktime", content)
    requests = []

    def handle(request):
        if not request.url.params.get("alt"):
            return httpx.Response(200, json=meta)
        requests.append(request.headers.get("Range"))
        if len(requests) == 1:
            return httpx.Response(200, stream=Interruption())
        if return_status == 206:
            return httpx.Response(206, headers={"Content-Range": "bytes 2-3/4"}, content=b"cd")
        if return_status == 416:
            return httpx.Response(416, headers={"Content-Range": "bytes */2"})
        return httpx.Response(200, content=content)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            api = drive_api.DriveApi(client, {})
            actual = await api.download(meta, {}, tmp_path / "source.part", None, 100,
                                        lambda _: None, lambda *_: None, lambda: None)
            assert actual[:2] == (len(content), hashlib.sha256(content).hexdigest())

    asyncio.run(run())
    assert requests == [None, "bytes=2-"]
    assert (tmp_path / "source.part").read_bytes() == content


@pytest.mark.parametrize("status,reason,code,retryable", [
    (429, "rateLimitExceeded", "drive_rate_limited", True),
    (403, "userRateLimitExceeded", "drive_rate_limited", True),
    (403, "downloadQuotaExceeded", "drive_quota_exhausted", False),
    (403, "forbidden", "drive_permission_denied", False),
])
def test_error_mapping(status, reason, code, retryable):
    response = httpx.Response(status, json={"error": {"errors": [{"reason": reason}], "message": "fixture-key"}})
    error = asyncio.run(drive_api._http_error(response))
    assert error.detail == {"code": code, "retryable": retryable}


@pytest.mark.parametrize("checksum", ["md5Checksum", "sha256Checksum"])
def test_mismatched_checksum_aborts(tmp_path, checksum):
    meta = metadata("f", "f.mov", "video/quicktime", b"abc")
    meta[checksum] = "0" * len(meta[checksum])

    async def run():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, content=b"abc"))
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(drive_api.DriveError, match="drive_checksum_mismatch"):
                await drive_api.DriveApi(client, {}).download(
                    meta, {}, tmp_path / "source.part", None, 100, lambda _: None, lambda *_: None, lambda: None,
                )

    asyncio.run(run())


def test_fair_large_slot_drains_smalls():
    async def run():
        slots = drive_ingest.DownloadSlots()
        released = {name: asyncio.Event() for name in "abcdL"}
        entered = []

        async def enter(name, large=False):
            async with slots.hold(large):
                entered.append(name)
                await released[name].wait()

        small = [asyncio.create_task(enter(name)) for name in "abc"]
        await asyncio.sleep(0)
        assert entered == list("abc")
        big = asyncio.create_task(enter("L", large=True))
        later = asyncio.create_task(enter("d"))
        await asyncio.sleep(0)
        released["a"].set()
        await small[0]
        assert entered == list("abc")
        released["b"].set()
        released["c"].set()
        await asyncio.gather(*small)
        assert entered == list("abcL")
        released["L"].set()
        await big
        released["d"].set()
        await later
        assert entered == list("abcLd")

    asyncio.run(run())
