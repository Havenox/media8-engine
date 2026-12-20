import errno
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from media8_engine import storage_manager as storage
from media8_engine.api import create_app
from media8_engine.config import Settings


def settings(tmp_path, **fields):
    return Settings(m8_studio_data=tmp_path / "studio", state_dir=tmp_path / "state",
                    jobs_dir=tmp_path / "jobs", api_key="", **fields)


def test_single_pass_keeps_legacy_totals_and_detects_partial(monkeypatch, tmp_path):
    cfg = settings(tmp_path)
    root = cfg.projects_dir / "demo"
    for index, rel in enumerate(("inbox/source", "derived/timing", "recipe/cuts", "hf/index.html",
                                 "hf/renders/preview", "renders/final", "outside.bin"), 1):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * index * 20000)

    scopes = ("inbox", "derived", "recipe", "hf", "renders")
    mb = lambda path: sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) / 1024**2
    expected = {key: round(mb(root / key) + (mb(root / "hf/renders") if key == "renders" else 0), 2)
                for key in scopes}
    client = TestClient(create_app(cfg))
    entry = client.get("/v1/projects").json()["projects"][0]
    assert entry["breakdown_mb"] == expected
    assert entry["total_mb"] == round(mb(root), 2)
    assert entry["studio_url"].endswith("/#project/demo")

    (root / "hf/corrupt").touch()
    (root / "hf/secret").mkdir()
    (root / "hf/unknown").touch()
    scan = os.scandir

    class WrappedEntry:
        def __init__(self, entry):
            self.entry = entry
            self.name = entry.name
            self.path = entry.path

        def stat(self, **kwargs):
            if self.name == "corrupt":
                raise OSError(errno.EINVAL, "ilegível")
            if self.name == "unknown":
                raise OSError(errno.EIO, "ilegível")
            return self.entry.stat(**kwargs)

    from contextlib import contextmanager

    @contextmanager
    def scanned(path):
        if Path(path) == root / "hf/secret":
            raise PermissionError(errno.EACCES, "ilegível")
        with scan(path) as entries:
            yield (WrappedEntry(entry) for entry in entries) if Path(path) == root / "hf" else entries

    monkeypatch.setattr(os, "scandir", scanned)
    response = client.get("/v1/projects")
    assert response.status_code == 200
    partial = response.json()["projects"][0]
    assert partial["sizes_partial"] is True
    assert partial["unreadable_entries"] == 3
    assert partial["total_mb"] == entry["total_mb"]
    assert partial["breakdown_mb"] == expected


@pytest.mark.parametrize("error", [TimeoutError("private"), OSError(errno.EINVAL, "private")])
def test_light_hot_bypasses_scans_and_s3_and_catalog_falls_back(tmp_path, monkeypatch, error):
    cfg = settings(tmp_path, storage_backend="s3")
    root = cfg.projects_dir / "demo"
    (root / "hf").mkdir(parents=True)
    (root / "hf/index.html").touch()
    client = TestClient(create_app(cfg))
    s3_calls = []

    def unavailable(_cfg, *, catalog_only):
        s3_calls.append(catalog_only)
        raise error

    monkeypatch.setattr(storage, "_create_s3_client", unavailable)
    scan = os.scandir

    def only_roots(path):
        if Path(path) == root:
            raise AssertionError("consulta leve não deve varrer o projeto")
        return scan(path)

    monkeypatch.setattr(os, "scandir", only_roots)
    hot = client.get("/v1/projects?tier=hot&include_sizes=false")
    assert hot.status_code == 200 and s3_calls == []
    default_hot = client.get("/v1/projects?include_sizes=false")
    assert default_hot.status_code == 200 and s3_calls == []
    item = hot.json()["projects"][0]
    assert item["has_hf_index"] and item["studio_url"].endswith("/#project/demo")
    assert item["sizes_included"] is False and item["total_mb"] is None and item["breakdown_mb"] is None
    assert default_hot.json()["projects"] == [item]
    response = client.get("/v1/projects?tier=all&include_sizes=false")
    assert response.status_code == 200 and s3_calls == [True]
    assert response.json()["degraded"] is True
    assert response.json()["unavailable_tiers"] == ["WARM", "COLD"]
    assert response.json()["projects"] == [item] and "private" not in response.text
