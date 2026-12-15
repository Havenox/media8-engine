import asyncio
import hashlib
import json
import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from media8_engine import storage_format as fmt, storage_manager as sm
from media8_engine.api import create_app
from media8_engine.storage_guard import StorageConflict, StorageUnavailable, guarded_work, mutation
from media8_engine.storage_v2 import StorageV2, blob_key
from test_storage_s3 import FakeS3Client, _make_settings


def plant(cfg, slug, files, empty=()):
    root = cfg.projects_dir / slug
    root.mkdir(parents=True)
    for name in empty:
        (root / name).mkdir(parents=True)
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, ns=(1700000000000000000, 1700000000123456700))
    return root


def archive(cfg, client, slug, tier="WARM", **kwargs):
    return sm.transition_tier(cfg, slug, tier, s3_client=client, **kwargs)


def purge(cfg, client, slug):
    return sm.purge_total(cfg, slug, confirm=True, confirm_slug=slug, s3_client=client)


def test_v2_roundtrip_metadata_and_signed_commit(tmp_path):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    source = plant(cfg, "material", {"inbox/references/ref.mp4": b"m" * fmt.LIMIT, "hf/index.html": b"<html>",
        "qa/a.json": b"{}", "recipe/storage_state.json": b'{"old":true}', "feedback/f.json": b"{}", ".root": b"bytes"},
        empty=("empty/child", "hf/assets/empty"))
    before = fmt.inventory(source)
    result = archive(cfg, client, "material")
    assert result["integrity"]["new_blobs"] == 1
    assert not source.exists()
    assert [p["project_id"] for p in sm.list_all_projects(cfg, s3_client=client)] == ["material"]
    record, = StorageV2(cfg, client).catalog.active("material")
    manifest_key = next(k for k in client.buckets[cfg.s3_bucket_warm] if k.endswith("/manifest.json"))
    store = client.buckets[cfg.s3_bucket_warm]
    raw, meta = store[manifest_key]
    store[manifest_key] = raw.replace(b'"old"', b'"bad"') + b" ", meta
    with pytest.raises(fmt.StorageIntegrityError):
        archive(cfg, client, "material", "HOT")
    assert not source.exists()
    store[manifest_key] = raw, meta
    baseline = set(store)
    got = archive(cfg, client, "material", "HOT")
    assert got["integrity"]["rollback_generation_retained"]
    assert fmt.inventory(source) == before
    assert set(store) == baseline
    assert StorageV2(cfg, client).catalog.active("material")[0]["snapshot_id"] == record["snapshot_id"]


def test_catalog_recovers_remote_commit_and_retries_without_reupload(tmp_path, monkeypatch):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    source = plant(cfg, "resume", {"inbox/a.mp4": b"x" * fmt.LIMIT, "recipe/title.json": b"{}"})
    before = fmt.inventory(source)
    service = StorageV2(cfg, client)
    commit = service.catalog.__class__.commit
    def crash(*_):
        raise OSError("crash after remote commit")
    monkeypatch.setattr(service.catalog.__class__, "commit", crash)
    with pytest.raises(OSError, match="crash"):
        archive(cfg, client, "resume")
    assert fmt.inventory(source) == before
    pending, = service.catalog.rows("resume")
    assert pending["state"] == "pending"
    assert service.catalog.refs()[pending["snapshot_id"]]
    assert any(k.endswith("commit.json") for k in client.buckets[cfg.s3_bucket_warm])
    monkeypatch.setattr(service.catalog.__class__, "commit", commit)
    archive(cfg, client, "resume")
    assert not source.exists()
    assert service.catalog.active("resume")[0]["snapshot_id"] == pending["snapshot_id"]
    archive(cfg, client, "resume", "HOT")
    assert fmt.inventory(source) == before


def test_warm_aborts_on_read_failure_drift_and_cross_project_dependency(tmp_path, monkeypatch):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    source = plant(cfg, "a", {"inbox/a.mp4": b"x" * fmt.LIMIT})
    original = fmt.sha_file
    with monkeypatch.context() as patch:
        def fail(path):
            if path == source / "inbox/a.mp4":
                raise OSError("media read failed")
            return original(path)
        patch.setattr(fmt, "sha_file", fail)
        with pytest.raises(OSError, match="media read failed"):
            archive(cfg, client, "a")
    assert source.is_dir() and not client.buckets[cfg.s3_bucket_warm]
    with monkeypatch.context() as patch:
        write = client.upload_file
        def drift(*args, **kwargs):
            write(*args, **kwargs)
            (source / ".new").write_text("during upload")
        patch.setattr(client, "upload_file", drift)
        with pytest.raises(StorageConflict, match="mudou"):
            archive(cfg, client, "a")
    assert (source / ".new").is_file() and (source / "inbox/a.mp4").is_file()
    plant(cfg, "b", {"recipe/cut.json": b'{"media":"/data/m8studio/projects/a/inbox/a.mp4"}'})
    with pytest.raises(StorageConflict, match="projetos HOT: b"):
        archive(cfg, client, "a")
    with pytest.raises(StorageConflict, match="projetos HOT: b"):
        purge(cfg, client, "a")
    with mutation(cfg, "a"):
        with pytest.raises(StorageConflict, match="em uso"):
            archive(cfg, client, "a")


def test_gc_keeps_shared_revives_quarantine_and_is_opt_in(tmp_path):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    cfg.warm_cas_gc_grace_days = 1
    shared = b"S" * fmt.LIMIT
    revive = b"R" * fmt.LIMIT
    expire = b"E" * fmt.LIMIT
    key = lambda content: blob_key(hashlib.sha256(content).hexdigest())
    plant(cfg, "asset-a", {"inbox/shared.mp4": shared, "inbox/revive.mp4": revive, "inbox/expire.mp4": expire})
    root = plant(cfg, "asset-b", {"inbox/shared.mp4": shared, "recipe/spec.json": b"{}"})
    b_tree = fmt.inventory(root)
    archive(cfg, client, "asset-a")
    assert archive(cfg, client, "asset-b")["integrity"]["new_blobs"] == 0
    purge(cfg, client, "asset-a")
    s3 = client.buckets[cfg.s3_bucket_warm]
    service = StorageV2(cfg, client)
    assert service.gc(dry_run=False, now=100)["deleted"] == []
    assert service.gc(dry_run=False, now=100000)["deleted"] == []
    assert key(expire) in s3
    plant(cfg, "asset-c", {"inbox/revive.mp4": revive})
    assert archive(cfg, client, "asset-c")["integrity"]["new_blobs"] == 0
    cfg.warm_cas_gc_physical_delete_enabled = True
    assert service.gc(dry_run=True, now=100001)["deleted"] == []
    assert len(service.gc(dry_run=False, now=100001)["deleted"]) == 1
    assert key(expire) not in s3 and key(revive) in s3 and key(shared) in s3
    archive(cfg, client, "asset-b", "HOT")
    assert fmt.inventory(root) == b_tree


@pytest.mark.parametrize("keep", [True, False])
def test_cold_keeps_distinct_paths_and_never_fetches_excluded_blobs(tmp_path, monkeypatch, keep):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    plant(cfg, "archive", {"recipe/a.json": b"{}", "hf/renders/a.mp4": b"1" * fmt.LIMIT,
                          "renders/a.mp4": b"2" * fmt.LIMIT, "inbox/raw.mp4": b"3" * fmt.LIMIT})
    archive(cfg, client, "archive")
    get = client.get_object
    gets = []
    def tracing(**kwargs):
        gets.append(kwargs["Key"])
        return get(**kwargs)
    monkeypatch.setattr(client, "get_object", tracing)
    archive(cfg, client, "archive", "COLD", keep_renders_in_cold=keep)
    assert sum(k.startswith("v2/blobs/") for k in gets) == (2 if keep else 0)
    assert any(k.endswith("/cold.tar.zst") for k in client.buckets[cfg.s3_bucket_cold])
    archive(cfg, client, "archive", "HOT")
    source = cfg.projects_dir / "archive"
    assert (source / "recipe/a.json").read_bytes() == b"{}"
    assert (source / "hf/renders/a.mp4").exists() is keep
    if keep:
        assert (source / "hf/renders/a.mp4").read_bytes() != (source / "renders/a.mp4").read_bytes()


def test_admin_gc_and_upload_admission(tmp_path, monkeypatch):
    cfg, fake = _make_settings(tmp_path), FakeS3Client()
    cfg.admin_api_key = "test-admin"
    monkeypatch.setattr(sm, "_create_s3_client", lambda settings: fake)
    plant(cfg, "locked", {"recipe/a.json": b"{}"})
    from media8_engine.storage_guard import fence
    with TestClient(create_app(cfg)) as http:
        assert http.post("/v1/storage/gc").status_code == 403
        result = http.post("/v1/storage/gc", headers={"X-Admin-Key": "test-admin"})
        assert result.json()["dry_run"] is True
        with fence(cfg.state_dir, "project:locked"):
            assert http.post("/v1/projects/locked/upload-raw?filename=a.txt", content=b"new").status_code == 409


def test_lossless_digest_is_discovered_across_generations(tmp_path):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    sound = b"W" * fmt.LIMIT
    plant(cfg, "one", {"inbox/a.wav": sound})
    plant(cfg, "two", {"inbox/b.wav": sound})
    assert archive(cfg, client, "one")["integrity"]["new_blobs"] == 0
    assert archive(cfg, client, "two")["integrity"]["new_blobs"] == 1
    assert blob_key(hashlib.sha256(sound).hexdigest()) in client.buckets[cfg.s3_bucket_warm]


def test_rearchive_keeps_unchanged_single_lossless_files_in_bundle(tmp_path):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    root = plant(cfg, "edit", {
        "inbox/unique.wav": b"W" * fmt.LIMIT,
        "renders/final.mp4": b"V" * fmt.LIMIT,
        "recipe/spec.json": b"{}",
    })
    first = archive(cfg, client, "edit")["integrity"]
    assert first["new_blobs"] == 1
    archive(cfg, client, "edit", "HOT")
    (root / "recipe/spec.json").write_bytes(b'{"revision":2}')
    (root / "renders/final.mp4").write_bytes(b"E" * fmt.LIMIT)
    second = archive(cfg, client, "edit")["integrity"]
    assert second["new_blobs"] == 1
    assert second["new_objects"] == 4
    wav_key = blob_key(hashlib.sha256(b"W" * fmt.LIMIT).hexdigest())
    assert wav_key not in client.buckets[cfg.s3_bucket_warm]


def test_drvfs_timestamp_precision_only_changes_mtime(tmp_path, monkeypatch):
    root = tmp_path / "files"
    root.mkdir()
    (root / "source.wav").write_bytes(b"WAV")
    path_type = type(root)
    original = path_type.read_text
    monkeypatch.setattr(path_type, "read_text", lambda path, *a, **k:
        f"1 0 0:1 / / rw - overlay overlay rw\n2 1 0:2 / {root} rw - 9p C: rw,aname=drvfs;path=C:;uid=0\n"
        if path.as_posix() == "/proc/self/mountinfo" else original(path, *a, **k))
    if os.name == "nt" or not Path("/proc/self/mountinfo").is_file():
        pytest.skip("mountinfo linux")
    tree = fmt.inventory(root)
    assert fmt.timestamp_precision(root) == 1_000_000_000
    normalized = fmt.normalize_mtimes(tree, fmt.timestamp_precision(root))
    fmt.apply_metadata(root, normalized)
    assert fmt.inventory(root) == normalized
    assert normalized["entries"][0]["sha256"] == tree["entries"][0]["sha256"]
    assert normalized["entries"][0]["mtime_ns"] % 1_000_000_000 == 0
    assert fmt.timestamp_precision(root.parent) == 1


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "case_collision"])
def test_warm_unsupported_types_leave_source_and_s3_untouched(tmp_path, kind):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    root = plant(cfg, "unsupported", {"a.txt": b"original"})
    alias = root / ("A.txt" if kind == "case_collision" else "alias.txt")
    try:
        if kind == "symlink":
            alias.symlink_to(root / "a.txt")
        elif kind == "hardlink":
            os.link(root / "a.txt", alias)
        else:
            if os.name == "nt":
                pytest.skip("requer filesystem case-sensitive")
            alias.write_bytes(b"different")
    except OSError as exc:
        pytest.skip(str(exc))
    with pytest.raises(fmt.StorageIntegrityError):
        archive(cfg, client, "unsupported")
    assert alias.exists() and not client.buckets[cfg.s3_bucket_warm]


def test_existing_blob_is_verified_with_get_and_never_overwritten(tmp_path):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    raw = b"r" * fmt.LIMIT
    root = plant(cfg, "guard-get", {"inbox/source.mp4": raw})
    digest = hashlib.sha256(raw).hexdigest()
    key = blob_key(digest)
    corrupt = b"s" * len(raw)
    client.buckets[cfg.s3_bucket_warm][key] = corrupt, {"sha256": digest}
    with pytest.raises(fmt.StorageIntegrityError, match="corpo remoto"):
        archive(cfg, client, "guard-get")
    assert client.buckets[cfg.s3_bucket_warm][key][0] == corrupt
    assert (root / "inbox/source.mp4").read_bytes() == raw


def test_purge_and_archive_not_blocked_by_unrelated_project_guarded_work(tmp_path):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    plant(cfg, "other-proj", {"recipe/a.json": b"{}"})
    target = plant(cfg, "target-proj", {"recipe/a.json": b"{}"})
    archive_target = plant(cfg, "archive-proj", {"recipe/a.json": b"{}"})

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()

        async def work():
            started.set()
            await release.wait()
            return "done"

        task = asyncio.create_task(guarded_work(cfg, "other-proj", work)())
        await started.wait()
        try:
            with pytest.raises(StorageConflict, match="em uso"):
                await asyncio.to_thread(purge, cfg, client, "other-proj")
            res = await asyncio.to_thread(purge, cfg, client, "target-proj")
            assert res["action"] == "PURGE_TOTAL"
            assert not target.exists()
            archived = await asyncio.to_thread(archive, cfg, client, "archive-proj")
            assert archived["tier"] == "WARM"
            assert not archive_target.exists()
        finally:
            release.set()
            assert await task == "done"

    asyncio.run(scenario())


def test_purge_waits_briefly_for_short_dependencies_mutation(tmp_path):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    plant(cfg, "other-proj", {"recipe/a.json": b"{}"})
    target = plant(cfg, "target-proj", {"recipe/a.json": b"{}"})
    entered = threading.Event()
    errors: list[BaseException] = []

    def hold_short_mutation():
        try:
            with mutation(cfg, "other-proj"):
                entered.set()
                time.sleep(0.2)
        except BaseException as exc:
            errors.append(exc)

    t = threading.Thread(target=hold_short_mutation)
    t.start()
    assert entered.wait(timeout=2.0)
    res = purge(cfg, client, "target-proj")
    t.join(timeout=2.0)
    assert not errors
    assert res["action"] == "PURGE_TOTAL"
    assert not target.exists()


def test_purge_hot_project_succeeds_degraded_when_s3_unavailable(tmp_path):
    from media8_engine.drive_catalog import state_path

    cfg, client = _make_settings(tmp_path), FakeS3Client()
    root = plant(cfg, "hot-only", {"recipe/a.json": b"{}"})
    drive_dir = state_path(cfg, "hot-only")
    drive_dir.mkdir(parents=True)
    (drive_dir / "state.json").write_text("{}", encoding="utf-8")

    def offline(**_kwargs):
        raise OSError("connect timeout")

    client.list_objects_v2 = offline  # type: ignore[method-assign]
    res = purge(cfg, client, "hot-only")
    assert res["action"] == "PURGE_TOTAL"
    assert res["degraded"] is True
    assert res["s3_cleanup_skipped"] is True
    assert "Catálogo S3 indisponível" in res["storage_warning"]
    assert not root.exists()
    assert not drive_dir.exists()
    audit_lines = (cfg.state_dir / "purge_audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert any(json.loads(line)["project_id"] == "hot-only" for line in audit_lines)


def test_purge_v2_project_fails_closed_when_s3_unavailable(tmp_path, monkeypatch):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    root = plant(cfg, "v2-hot", {"recipe/a.json": b"{}", "inbox/clip.mp4": b"V" * fmt.LIMIT})
    archive(cfg, client, "v2-hot")
    archive(cfg, client, "v2-hot", "HOT")
    assert root.is_dir()

    class OfflineS3:
        def list_objects_v2(self, **_kwargs):
            raise OSError("connect timeout")

        def get_paginator(self, _name):
            raise OSError("connect timeout")

    monkeypatch.setattr(sm, "_create_s3_client", lambda *a, **k: OfflineS3())
    with pytest.raises(StorageUnavailable, match="Storage S3 indisponível"):
        sm.purge_total(cfg, "v2-hot", confirm=True, confirm_slug="v2-hot")
    assert (root / "recipe/a.json").is_file()
    assert (root / "inbox/clip.mp4").is_file()

    with TestClient(create_app(cfg)) as http:
        resp = http.post(
            "/v1/projects/v2-hot/storage/purge-total",
            json={"confirm": True, "confirm_slug": "v2-hot"},
        )
        assert resp.status_code == 503
        assert "Storage S3 indisponível" in resp.json()["detail"]
    assert (root / "recipe/a.json").is_file()


def test_assert_no_inbox_dependents_detects_percent_encoded_reference(tmp_path):
    cfg, client = _make_settings(tmp_path), FakeS3Client()
    plant(cfg, "target-proj", {"inbox/raw.mp4": b"data"})
    plant(cfg, "ref-proj", {"recipe/cut.json": b'{"url":"projects%2Ftarget-proj%2Finbox%2Fraw.mp4"}'})
    with pytest.raises(StorageConflict, match="projetos HOT: ref-proj"):
        purge(cfg, client, "target-proj")
