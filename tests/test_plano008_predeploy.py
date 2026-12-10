from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest
from test_storage_s3 import FakeS3Client, _make_settings

from media8_engine import gsap_asset, scene_builder, storage_manager

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts/verify_plano_008"


def test_gsap_is_local_and_survives_s3_round_trip(tmp_path):
    cfg = _make_settings(tmp_path)
    fake = FakeS3Client()
    project = "_m8_plano008_offline"
    root = cfg.projects_dir / project
    scene_builder.compile_project_scenes(cfg, project, {"duration": 2})
    hf = root / "hf"
    expected = gsap_asset.bundled_bytes()
    html = (hf / "index.html").read_text(encoding="utf-8")
    assert '<script src="assets/gsap.min.js"></script>' in html
    assert "cdn.jsdelivr.net" not in html
    storage_manager.transition_tier(cfg, project, "WARM", s3_client=fake)
    storage_manager.transition_tier(cfg, project, "HOT", s3_client=fake)
    gsap_asset.validate_render(hf)
    assert (hf / gsap_asset.RELATIVE_URL).read_bytes() == expected
    (hf / gsap_asset.RELATIVE_URL).unlink()
    with pytest.raises(ValueError, match="ausente"):
        gsap_asset.validate_render(hf)


@pytest.mark.parametrize("missing", [True, False])
def test_invalid_gsap_bundle_aborts_compilation(tmp_path, monkeypatch, missing):
    cfg = _make_settings(tmp_path, backend="local-ssd")
    source = tmp_path / "gsap.min.js"
    if not missing:
        source.write_bytes(b"invalid")
    monkeypatch.setattr(gsap_asset, "SOURCE", source)
    with pytest.raises(ValueError, match="GSAP 3.14.2 local"):
        scene_builder.compile_project_scenes(cfg, "test", {"duration": 2})
    assert not (cfg.projects_dir / "test/hf/index.html").exists()


def test_legacy_cdn_script_localizes():
    legacy = b'<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>'
    assert (
        gsap_asset.localize_legacy(legacy)
        == b'<script src="assets/gsap.min.js"></script>'
    )


def test_capture_avg_only_and_mixed_payloads(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    from run_webgl_heavy_benchmark import capture_latency

    rounds = [
        {"result": {"render": {"perf": {"captureAvgMs": 66}}}},
        {"result": {"render": {"perf": {"capture": {"captureAvgMs": 73}}}}},
    ]
    summary = capture_latency(rounds)
    assert summary["missing_rounds"] == []
    assert summary["worst_observed_average_ms"] == 73
    assert summary["worst_reported_max_ms"] is None
    assert rounds[0]["capture_avg_ms"] == 66
    rounds.append(
        {"result": {"render": {"perf": {"captureAvgMs": 68, "captureMaxMs": 150}}}}
    )
    summary = capture_latency(rounds)
    assert summary["worst_observed_average_ms"] == 73
    assert summary["worst_reported_max_ms"] == 150
    assert summary["max_rounds"] == 1


def test_cleanup_when_compile_fails_leaves_other_projects_and_brand_kits(
    tmp_path, monkeypatch
):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import maintenance

    cfg = _make_settings(tmp_path)
    fake = FakeS3Client()
    kit = cfg.library_dir / "brand-kits/customer.json"
    kit.parent.mkdir(parents=True)
    kit.write_bytes(b"original")
    other = cfg.projects_dir / "customer"
    other.mkdir(parents=True)
    (other / "valuable").write_bytes(b"keep")
    calls = []

    def http(args, endpoint, body=None):
        calls.append(endpoint)
        _, _, _, slug, action = endpoint.split("/", 4)
        assert maintenance.PROJECT_PATTERN.fullmatch(slug)
        root = cfg.projects_dir / slug
        if action == "storage":
            try:
                return storage_manager.project_storage_status(cfg, slug, s3_client=fake)
            except FileNotFoundError:
                raise HTTPError(endpoint, 404, "Not found", {}, None)
        if action == "init":
            root.mkdir(parents=True, exist_ok=False)
            (root / "recipe").mkdir()
            (root / "recipe" / "artifact.json").write_text("{}")
        if action == "scene-compile":
            assert "brand_kit" not in body["spec"]
            storage_manager.transition_tier(cfg, slug, "WARM", s3_client=fake)
            raise RuntimeError("simulated failure")
        if action == "storage/purge-total":
            return storage_manager.purge_total(cfg, slug, s3_client=fake, **body)

    monkeypatch.setattr(maintenance, "http", http)
    packages = tmp_path / "client/skill-packages"
    package = packages / "demo/1.0.0"
    package.mkdir(parents=True)
    (packages / "library-seed.json").write_text("{}")
    (package / "manifest.json").write_text("{}")
    args = SimpleNamespace(studio_dir=cfg.m8_studio_data, client_dir=packages.parent)
    with pytest.raises(RuntimeError, match="simulated failure"):
        with maintenance.ephemeral_projects(args):
            maintenance.create_fixture(args, "demo")
    assert any(x.endswith("/purge-total") for x in calls)
    assert not fake.buckets["m8studio-warm"]
    assert (other / "valuable").read_bytes() == b"keep"
    assert kit.read_bytes() == b"original"
    with pytest.raises(ValueError, match="biblioteca"):
        maintenance.validate_report_path(cfg.m8_studio_data, kit)
