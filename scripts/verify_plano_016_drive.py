"""Controlled read-only Drive proof in a dedicated engine and RustFS lab."""

import json
import logging
import time
from collections import Counter
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi.testclient import TestClient

from media8_engine import api, drive_ingest, storage_manager, wave_cutter
from media8_engine.config import Settings

ROOT = "https://drive.google.com/drive/u/0/folders/1FS-hdlXwYvCdOh_KzSQCpE9BqjEV5gDk"
MAX_BYTES = 150_000_000
SLUG = "plano016-prova-publica"


class CountingTransport(httpx.AsyncHTTPTransport):
    def __init__(self, counts):
        super().__init__()
        self.counts = counts

    async def handle_async_request(self, request):
        assert request.method == "GET" and request.url.host == "www.googleapis.com"
        assert request.headers.get("x-goog-api-key") and "key" not in request.url.params
        if request.url.params.get("alt") == "media" or request.url.path.endswith("/export"):
            self.counts["media_requests"] += 1
        elif "pageToken" in request.url.params:
            self.counts["following_pages"] += 1
        elif "q" in request.url.params:
            self.counts["first_pages"] += 1
        else:
            self.counts["metadata_requests"] += 1
        return await super().handle_async_request(request)


def emit(event, **fields):
    print(json.dumps({"event": event, **fields}, ensure_ascii=True), flush=True)


def success(response, expected=200):
    assert response.status_code == expected, {"status": response.status_code, "body": response.json()}
    return response.json()


def run_job(client, prefix, scan_id, selected):
    ticket = success(client.post(prefix + "/drive/ingest", json={
        "scan_id": scan_id, "items": [{"drive_file_id": row["drive_file_id"], "role": "inbox"} for row in selected],
    }), 202)
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        job = success(client.get(ticket["status_url"]))
        if job["status"] in {"completed", "failed", "cancelled"}:
            assert job["status"] == "completed" and job["result"]["outcome"] == "success", job
            return job["result"]
        time.sleep(0.25)
    client.post(f"/v1/jobs/{ticket['job_id']}/cancel")
    raise TimeoutError("Drive proof exceeded its job deadline")


def main():
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    cfg = Settings(_env_file=None)
    lab = Path("/tmp/plan016-proof")
    for directory in (cfg.m8_studio_data, cfg.state_dir, cfg.jobs_dir, cfg.ingest_tmp_dir):
        assert lab in directory.resolve().parents, "The proof requires dedicated temporary paths"
    assert cfg.storage_backend == "s3" and urlsplit(cfg.s3_endpoint).hostname == "m8-plano016-rustfs"
    assert cfg.s3_bucket_warm == "plano016-warm" and cfg.s3_bucket_cold == "plano016-cold"
    assert cfg.google_drive_page_size < 100
    s3 = storage_manager._create_s3_client(cfg)
    for bucket in (cfg.s3_bucket_warm, cfg.s3_bucket_cold):
        s3.create_bucket(Bucket=bucket)

    counts = Counter()
    api.DriveIngestion = partial(drive_ingest.DriveIngestion, transport=lambda: CountingTransport(counts))
    project = wave_cutter.init_project_skeleton(cfg, SLUG)
    prefix = f"/v1/projects/{SLUG}"
    with TestClient(api.create_app(cfg)) as client:
        scan = success(client.post(prefix + "/drive/scan", json={"links": [ROOT]}))
        assert scan["complete"] and counts["media_requests"] == 0, scan["sources"]
        rows = []
        cursor = None
        while True:
            params = {"scan_id": scan["scan_id"], "limit": 20}
            if cursor:
                params["cursor"] = cursor
            page = success(client.get(prefix + "/drive/sources", params=params))
            rows.extend(page["nodes"])
            cursor = page["next_cursor"]
            if not cursor:
                break
        assert (project / "recipe/source_links.json").is_file()
        assert counts["following_pages"] and any(row["parent_node_id"] for row in rows)
        videos = [row for row in rows if row["suggested_category"] == "video" and row["selectable"]
                  and row["size_bytes"] and row["md5_checksum"]]
        emit("drive_scan", counts=dict(counts), total=len(rows),
             categories=dict(Counter(row["suggested_category"] for row in rows)),
             video_names=[row["name"] for row in videos],
             video_formats=dict(Counter(Path(row["name"]).suffix.lower() for row in videos)))
        selected = []
        for suffix in (".mov", ".mp4"):
            matches = sorted((row for row in videos if row["name"].lower().endswith(suffix)),
                             key=lambda row: row["size_bytes"])
            if matches and sum(row["size_bytes"] for row in [*selected, matches[0]]) <= MAX_BYTES:
                selected.append(matches[0])
        if not selected and videos:
            smallest = min(videos, key=lambda row: row["size_bytes"])
            if smallest["size_bytes"] <= MAX_BYTES:
                selected.append(smallest)
        assert selected, "No eligible video within the authorized download budget"
        baseline = run_job(client, prefix, scan["scan_id"], selected)
        assert len(baseline["items"]) in {1, 2} and baseline["downloaded_bytes"] <= MAX_BYTES
        assert (project / "recipe/media_identity.json").is_file()
        emit("drive_first_ingest", receipts=baseline["items"])
        after = counts["media_requests"]
        reused = run_job(client, prefix, scan["scan_id"], selected)
        assert reused["downloaded_bytes"] == 0 and counts["media_requests"] == after
        warm = success(client.post(prefix + "/storage/transition", json={"target_tier": "WARM"}))
        hot = success(client.post(prefix + "/storage/transition", json={"target_tier": "HOT"}))
        assert warm["to_tier"] == "WARM" and hot["integrity"]["manifest_verified"]
        restored = run_job(client, prefix, scan["scan_id"], selected)
        assert restored["downloaded_bytes"] == 0 and counts["media_requests"] == after
        emit("drive_ingest", receipts=baseline["items"], hot_reuse_bytes=reused["downloaded_bytes"],
             warm_hot_reuse_bytes=restored["downloaded_bytes"], media_requests=after, warm=warm["integrity"],
             restore=hot["integrity"])
        cold = success(client.post(prefix + "/storage/transition", json={
            "target_tier": "COLD", "keep_renders_in_cold": False,
        }))
        assert cold["to_tier"] == "COLD"
        purged = success(client.post(prefix + "/storage/purge-total", json={
            "confirm": True, "confirm_slug": SLUG,
        }))
        assert not project.exists()
        emit("drive_disposable_project_purged", action=purged["action"])


if __name__ == "__main__":
    main()
