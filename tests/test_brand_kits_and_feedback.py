from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from media8_engine import scene_builder
from media8_engine.api import create_app
from media8_engine.config import Settings
from media8_engine.gpu_lock import GpuLockManager
from media8_engine.mcp_gateway import create_mcp_server


def _cfg(tmp_path: Path) -> Settings:
    return Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
    )


def test_brand_kit_create_evolve_and_base_protection(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    app = create_app(cfg)

    with TestClient(app) as client:
        r = client.post(
            "/v1/library/brand-kits",
            json={
                "id": "cliente-clinicax",
                "name": "Clínica X",
                "inherits": "padrao-ouro-v2",
                "colors": {"accent": "#C9A25E"},
                "editorial_directives": ["Headline animada palavra a palavra nos 3s iniciais"],
                "avoid_rules": ["Sem trilha eletrônica"],
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["version"] == 1
        assert body["resolved"]["colors"]["accent"] == "#C9A25E"

        # Colisão sem overwrite retorna 409
        r_dup = client.post("/v1/library/brand-kits", json={"id": "cliente-clinicax", "name": "Clínica X"})
        assert r_dup.status_code == 409

        # Evolução incremental via PATCH (deep-merge + dedup diretivas + bump v2)
        r_patch = client.patch(
            "/v1/library/brand-kits/cliente-clinicax",
            json={
                "colors": {"warn": "#FF5544"},
                "rules": {"zoom_scale": 1.12},
                "add_editorial_directives": [
                    "Headline animada palavra a palavra nos 3s iniciais",
                    "Manter microfone sempre na máscara 2.5D",
                ],
                "source_project": "proj_1",
                "reason": "Rodada 2: zoom mais sutil e microfone preservado",
            },
        )
        assert r_patch.status_code == 200
        ev = r_patch.json()
        assert ev["version"] == 2
        assert ev["resolved"]["colors"]["accent"] == "#C9A25E"
        assert ev["resolved"]["colors"]["warn"] == "#FF5544"
        assert ev["resolved"]["rules"]["zoom_scale"] == 1.12
        assert len(ev["resolved"]["editorial_directives"]) == 2
        assert len(ev["resolved"]["changelog"]) == 2

        # Proteção do kit base padrao-ouro-v2
        (cfg.library_dir / "brand-kits" / "padrao-ouro-v2.json").write_text(
            '{"id":"padrao-ouro-v2","name":"Base"}', encoding="utf-8"
        )
        r_base = client.patch("/v1/library/brand-kits/padrao-ouro-v2", json={"reason": "tentativa sem permissão"})
        assert r_base.status_code == 403


def test_project_feedback_applies_overrides_and_promotes_to_brand_kit(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    app = create_app(cfg)
    proj = cfg.projects_dir / "corte_clinicax_01"
    (proj / "recipe").mkdir(parents=True, exist_ok=True)

    with TestClient(app) as client:
        client.post(
            "/v1/library/brand-kits",
            json={"id": "cliente-y", "name": "Cliente Y", "inherits": "padrao-ouro-v2"},
        )
        fb = client.post(
            "/v1/projects/corte_clinicax_01/feedback",
            json={
                "note": "Legenda um pouco menor e evitar zoom rápido",
                "scope": "brand_kit",
                "rule_patch": {"caption_font_px": 58, "zoom_in_duration_s": 0.62},
                "add_editorial_directives": ["Usar legenda discreta 58px"],
                "promote_to_brand_kit": "cliente-y",
            },
        )
        assert fb.status_code == 200
        res = fb.json()
        assert res["round"] == 1
        assert res["overrides_updated"] is True
        assert res["brand_kit_evolved"]["version"] == 2

        hist = client.get("/v1/projects/corte_clinicax_01/feedback").json()
        assert hist["count"] == 1
        resolved_proj = scene_builder.resolve_brand_kit(cfg, proj, "cliente-y")
        assert resolved_proj["rules"]["caption_font_px"] == 58
        assert resolved_proj["rules"]["zoom_in_duration_s"] == 0.62


def test_mcp_exposes_23_tools_after_phase1(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    mcp = create_mcp_server(cfg, GpuLockManager(cfg.state_dir))
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert len(names) >= 23
    assert {"m8_brand_kit_save", "m8_brand_kit_evolve", "m8_project_feedback_log"} <= names
