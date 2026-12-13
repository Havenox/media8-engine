import asyncio
import json
from contextlib import AsyncExitStack, asynccontextmanager
from hashlib import sha256

import httpx
import pytest
from fastapi.testclient import TestClient

from media8_engine import clients, storage_manager
from media8_engine import ref_profiles as refs
from media8_engine.api import create_app
from media8_engine.config import Settings
from media8_engine.schemas import IngestUrlRequest
from media8_engine.url_ingest import handle_ingest_url


class Lock:
    active = False

    @asynccontextmanager
    async def hold(self, **_):
        assert not self.active
        self.active = True
        try:
            yield
        finally:
            self.active = False


class Rea:
    def __init__(self, lock):
        self.lock = lock
        self.posts = []
        self.deletes = []
        self.keys = {}
        self.fail = None
        self.tree = {
            "shots": [
                {
                    "id": "s1",
                    "start": 0.2,
                    "end": 2,
                    "assets": {"sheet": "shots/a.jpg"},
                    "review": {"label": "person"},
                }
            ],
            "assets": {"storyboard": "storyboard.jpg"},
            "stems": {"vocals": "vocals.wav"},
        }
        self.raw = (json.dumps(self.tree, indent=3) + " \n").encode()

    async def request(self, req):
        url = req.url.path
        if url == "/v1/admin/drain":
            assert self.lock.active
            return httpx.Response(200, json={"drained": True})
        if req.method == "POST":
            assert self.lock.active
            assert req.url.params["wait"] == "false"
            key = req.url.params["idempotency_key"]
            self.posts.append(url)
            await asyncio.sleep(0.015)
            job_id = self.keys.setdefault(key, f"job_{len(self.keys) + 1}")
            return httpx.Response(
                200,
                json={"job_id": job_id, "status": "queued"},
            )
        if req.method == "GET" and url.rsplit("/", 1)[-1].startswith("job_"):
            assert self.lock.active
            return httpx.Response(200, json={"status": "completed", "result": {"summary_text": "ok"}})
        assert not self.lock.active
        if self.fail and url.endswith(self.fail):
            return httpx.Response(503)
        if req.method == "DELETE":
            self.deletes.append(url)
            return httpx.Response(200)
        if url.endswith("/breakdown"):
            return httpx.Response(200, content=self.raw)
        if url.endswith("/summary"):
            return httpx.Response(200, text="Resumo")
        return httpx.Response(200, content=("asset:" + url.rsplit("/", 1)[-1]).encode())


def test_profile_transaction_and_coverage(tmp_path, monkeypatch):
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        state_dir=tmp_path / "state",
        jobs_dir=tmp_path / "jobs",
        storage_backend="local-ssd",
    )
    lock = Lock()
    fake = Rea(lock)
    real = httpx.AsyncClient
    monkeypatch.setattr(
        clients.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(fake.request), **kw),
    )
    path = cfg.projects_dir / "example" / "inbox" / "original.mp4"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"reference")
    root = refs.library_root(cfg)

    async def collect():
        fake.fail = "/a.jpg"
        with pytest.raises(httpx.HTTPStatusError):
            await clients.analyze_reference_via_rea(
                cfg, lock, server_path=path, ocr=False
            )
        assert not fake.deletes and not refs.catalog(root)
        assert list(root.glob("*/.staging-*/pending.json"))
        fake.fail = None
        a, b = await asyncio.gather(
            *(
                clients.analyze_reference_via_rea(
                    cfg, lock, server_path=path, ocr=False
                )
                for _ in range(2)
            )
        )
        assert a == b and len(fake.posts) == len(fake.deletes) == 1
        other = tmp_path / "new-name.mp4"
        other.write_bytes(path.read_bytes())
        c = await clients.analyze_file_via_rea(cfg, lock, file_path=other, ocr=True)
        assert a["ref_profile"] == c["ref_profile"] and c["revision"] == 2
        assert len(fake.posts) == 2 and fake.posts[-1].endswith("/decompose")
        return a

    result = asyncio.run(collect())
    profile = result["ref_profile"]
    doc = refs.catalog(root, sha256=sha256(b"reference").hexdigest())[0]
    directory = refs.revision_dir(root, profile, 1)
    assert (directory / "breakdown.json").read_bytes() == fake.raw
    assert refs.sha(directory / "breakdown.json") == doc["breakdown_sha256"]
    for rel, entry in json.loads((directory / "files.json").read_text()).items():
        assert refs.sha(directory / entry["path"]) == entry["sha256"]
    assert (directory / "files/stems/vocals.wav").exists()
    assert refs.evidence(root, profile, 1, "/shots/0/review/label") == "person"
    storage_manager.transition_tier(cfg, "example", "WARM")
    assert (directory / "breakdown.json").read_bytes() == fake.raw
    with TestClient(create_app(cfg)) as api:
        endpoint = f"/v1/library/ref-profiles/{profile}/1"
        assert api.get(endpoint + "/breakdown").content == fake.raw
        assert api.get(endpoint + "/files/shots/a.jpg").content == b"asset:a.jpg"
        assert (
            api.get(endpoint + "/evidence", params={"pointer": "/shots/0/id"}).json()
            == "s1"
        )
        assert (
            api.get(endpoint + "/evidence", params={"pointer": "/shots/99"}).status_code
            == 404
        )


def test_url_lookup_before_download_and_variants(tmp_path, monkeypatch):
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        ingest_tmp_dir=tmp_path / "tmp",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
    )
    lock = Lock()
    fake = Rea(lock)
    real = httpx.AsyncClient
    monkeypatch.setattr(
        clients.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(fake.request), **kw),
    )
    inspected = []
    downloaded = []

    async def inspect(_cfg, *, url, **options):
        inspected.append(url)
        return {"id": "abc123", "platform": "video-host", "normalized_url": url}

    async def stream(_cfg, *, url, max_height, **kw):
        assert url in inspected
        downloaded.append(url)
        data = str(max_height).encode()
        return AsyncExitStack(), httpx.Response(
            200, headers={"x-media-sha256": sha256(data).hexdigest()}, content=data
        )

    monkeypatch.setattr(clients, "inspect_url_via_downloader", inspect)
    monkeypatch.setattr(clients, "open_downloader_stream", stream)

    def query(url, height):
        return handle_ingest_url(
            cfg,
            lock,
            IngestUrlRequest(url=url, intent="rea_analyze", max_height=height),
        )

    async def scenario():
        a, b = await asyncio.gather(
            query("https://example.org/watch?id=123&utm_source=me", 720),
            query("https://example.org/s/abc", 720),
        )
        c = await query("https://example.org/s/abc", 1080)
        assert (
            a["rea"]["ref_profile"]
            == b["rea"]["ref_profile"]
            == c["rea"]["ref_profile"]
        )
        assert a["rea"]["revision"] == b["rea"]["revision"] == 1
        assert c["rea"]["revision"] == 2

    asyncio.run(scenario())
    assert len(inspected) == 3 and len(downloaded) == len(fake.posts) == 2
    docs = refs.catalog(
        refs.library_root(cfg), platform="video-host", stable_id="abc123"
    )
    assert (
        len(docs) == 2
        and len(refs.publications(refs.library_root(cfg), docs[0])[0]["aliases"]) == 2
    )
    assert len({doc["variant"]["sha256"] for doc in docs}) == 2


@pytest.mark.parametrize(
    "name", ["../secret.jpg", "C:/tmp/x.jpg", "%2E%2E/bad.png", "/root/report.md"]
)
def test_escape_is_rejected(tmp_path, name):
    with pytest.raises(ValueError):
        list(refs.artifact_paths({"assets": {"file": name}}, tmp_path))
