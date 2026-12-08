"""Testes das correções pós-sessão da Shay (B1–B6) e integração com hf-renderer nativo."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from media8_engine import asset_curator, camera_captions, clients, scene_builder, wave_cutter
from media8_engine.api import create_app
from media8_engine.config import Settings
from media8_engine.scheduler import ResourceScheduler


def _cfg(tmp_path: Path) -> Settings:
    lib = tmp_path / "m8" / "library"
    (lib / "brand-kits").mkdir(parents=True, exist_ok=True)
    (lib / "fonts").mkdir(parents=True, exist_ok=True)
    (lib / "icons").mkdir(parents=True, exist_ok=True)
    (lib / "vendor").mkdir(parents=True, exist_ok=True)
    (lib / "brand-kits" / "padrao-ouro-v2.json").write_text(
        json.dumps({"id": "padrao-ouro-v2", "colors": {"accent": "#E6D2A8"}}),
        encoding="utf-8",
    )
    return Settings(
        m8_studio_data=tmp_path / "m8",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
        vendor_helpers_dir=Path("/app/vendor_helpers"),
    )


def test_b1_normalize_asset_output_name_strips_prefixes_and_blocks_traversal() -> None:
    assert (
        asset_curator.normalize_asset_output_name(
            "assets/cutouts/hook.webm", strip_prefixes=asset_curator.CUTOUT_PREFIXES, default_ext=".webm"
        )
        == "hook.webm"
    )
    assert (
        asset_curator.normalize_asset_output_name(
            "hf/assets/cutouts/cuidado", strip_prefixes=asset_curator.CUTOUT_PREFIXES, default_ext=".webm"
        )
        == "cuidado.webm"
    )
    assert (
        asset_curator.normalize_asset_output_name(
            "assets/stock/broll_1", strip_prefixes=asset_curator.BROLL_PREFIXES, default_ext=".mp4"
        )
        == "broll_1.mp4"
    )
    with pytest.raises(ValueError):
        asset_curator.normalize_asset_output_name(
            "../evil.webm", strip_prefixes=asset_curator.CUTOUT_PREFIXES, default_ext=".webm"
        )
    with pytest.raises(ValueError):
        asset_curator.normalize_asset_output_name(
            "custom/sub/hook.webm", strip_prefixes=asset_curator.CUTOUT_PREFIXES, default_ext=".webm"
        )


def test_b1_cutout_endpoint_rejects_bad_output_name_fast_with_422(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    proj = cfg.projects_dir / "p_b1"
    (proj / "derived").mkdir(parents=True, exist_ok=True)
    (proj / "derived" / "cut.mp4").write_bytes(b"FAKE")

    with TestClient(create_app(cfg)) as client:
        r = client.post(
            "/v1/projects/p_b1/cutout",
            json={"output_name": "../escape.webm", "start": 0.0, "duration": 2.0},
        )
        assert r.status_code == 422


def test_b2_sfx_ptbr_synonyms_and_atomic_422_on_invalid_level(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    proj = cfg.projects_dir / "p_b2"
    cenas_dir = proj / "hf" / "compositions" / "cenas"
    cenas_dir.mkdir(parents=True, exist_ok=True)
    sentinel_idx = "<html>SENTINEL_INDEX</html>"
    (proj / "hf" / "index.html").write_text(sentinel_idx, encoding="utf-8")

    # Sinônimo PT-BR "leve" deve funcionar normalmente
    ok_spec = {
        "duration": 10.0,
        "sfx_events": [{"t": 1.5, "tipo": "pop", "nivel": "leve"}],
        "scenes": [{"id": "s01", "type": "live_blocks", "start": 0.0, "end": 10.0, "blocks": [{"small": "Oi", "main": "OK"}]}],
    }
    res = scene_builder.compile_project_scenes(cfg, "p_b2", ok_spec)
    assert res["sfx_count"] == 1
    assert '<audio id="som0"' in (proj / "hf" / "index.html").read_text(encoding="utf-8")

    # Nível realmente inválido deve retornar HTTP 422 sem corromper o index.html existente
    compiled_html = (proj / "hf" / "index.html").read_text(encoding="utf-8")
    bad_spec = {
        "duration": 10.0,
        "sfx_events": [{"t": 1.5, "tipo": "pop", "nivel": "nivel_inexistente"}],
        "scenes": [{"id": "s01", "type": "live_blocks", "start": 0.0, "end": 10.0, "blocks": [{"small": "NOVO", "main": "NAO_GRAVAR"}]}],
    }
    with TestClient(create_app(cfg)) as client:
        r = client.post("/v1/projects/p_b2/scene-compile", json={"spec": bad_spec})
        assert r.status_code == 422
        assert "nivel_inexistente" in r.json()["detail"]

        sfx_lib = client.get("/v1/library/sfx").json()
        assert "levels" in sfx_lib
        assert sfx_lib["levels"]["aliases"]["leve"] == "discreto"

    assert (proj / "hf" / "index.html").read_text(encoding="utf-8") == compiled_html


def test_b3_cut_timeline_fallback_in_derived(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    proj = cfg.projects_dir / "p_b3"
    (proj / "derived").mkdir(parents=True, exist_ok=True)
    (proj / "recipe").mkdir(parents=True, exist_ok=True)
    (proj / "derived" / "cut_timeline.json").write_text(
        json.dumps({"duration": 12.5, "segments": [{"out_start": 0.0}, {"out_start": 4.25}, {"out_start": 8.75}]}),
        encoding="utf-8",
    )
    (proj / "recipe" / "palavras_onda.json").write_text(
        json.dumps({"palavras": [{"text": "Teste", "start": 0.2, "end": 0.6}]}),
        encoding="utf-8",
    )
    assert wave_cutter.load_cut_points(proj) == [4.25, 8.75]
    words_payload = camera_captions.get_project_words_payload(cfg, "p_b3")
    assert words_payload["cuts"] == [4.25, 8.75]
    assert words_payload["duration_s"] == 12.5


def test_b4_removes_dead_perspective_clippath_and_warns_duplicate_cut_video(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    spec = {
        "duration": 10.0,
        "scenes": [
            {"id": "s01", "type": "live_blocks", "start": 0.0, "end": 5.0, "blocks": [{"small": "A", "main": "B"}]},
            {
                "id": "s02",
                "type": "custom_html",
                "start": 5.0,
                "end": 10.0,
                "html": '<template id="s02-template"><div id="root"><video src="assets/cut.mp4"></video></div></template>',
            },
        ],
    }
    res = scene_builder.compile_project_scenes(cfg, "p_b4", spec)
    proj = cfg.projects_dir / "p_b4"
    s01_html = (proj / "hf" / "compositions" / "cenas" / "s01.html").read_text(encoding="utf-8")
    index_html = (proj / "hf" / "index.html").read_text(encoding="utf-8")
    assert "perspective:" not in s01_html
    assert '"clipPath"' not in index_html
    assert any("assets/cut.mp4" in w for w in res["warnings"])


def test_b6_render_client_uses_relative_project_dir_streams_output_and_reports_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _cfg(tmp_path)
    proj = cfg.projects_dir / "p_b6"
    (proj / "hf").mkdir(parents=True, exist_ok=True)
    (proj / "renders").mkdir(parents=True, exist_ok=True)

    captured_payload: dict[str, object] = {}

    class _StreamResp:
        def __init__(self, lines: list[str] | None = None, chunks: list[bytes] | None = None):
            self._lines = lines or []
            self._chunks = chunks or []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def raise_for_status(self):
            return None

        async def aiter_lines(self):
            for ln in self._lines:
                yield ln

        async def aiter_bytes(self, _chunk_size: int = 1024):
            for ch in self._chunks:
                yield ch

    class _MockAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def stream(self, method: str, url: str, **kwargs):
            if method == "POST" and url.endswith("/render/stream"):
                captured_payload.update(kwargs.get("json") or {})
                sse = [
                    'data: {"type":"progress","stage":"capturing","progress":40,"framesRendered":40,"totalFrames":100}',
                    'data: {"type":"complete","outputUrl":"/outputs/tok123","perf":{"totalElapsedMs":500}}',
                ]
                return _StreamResp(lines=sse)
            if method == "GET" and url.endswith("/outputs/tok123"):
                return _StreamResp(chunks=[b"MP4_", b"STREAM_", b"OK"])
            raise AssertionError(f"{method} {url}")

    monkeypatch.setattr("media8_engine.clients.httpx.AsyncClient", _MockAsyncClient)

    lock = ResourceScheduler(cfg.state_dir)
    out_mp4 = proj / "renders" / "raw_final.mp4"
    stages: list[str] = []

    from media8_engine.job_queue import _current_stage_reporter

    tok = _current_stage_reporter.set(stages.append)
    try:
        res = asyncio.run(
            clients.render_project_via_hf(
                cfg, lock, project_hf_dir=proj / "hf", output_mp4=out_mp4, quality="delivery", fps=30, gpu=True
            )
        )
    finally:
        _current_stage_reporter.reset(tok)

    assert captured_payload["projectDir"] == "p_b6/hf"
    assert out_mp4.read_bytes() == b"MP4_STREAM_OK"
    assert res["size_bytes"] == 13
    assert any("capturing: 40/100 (40%)" == s for s in stages)
