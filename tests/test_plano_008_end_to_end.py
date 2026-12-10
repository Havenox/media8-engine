import json
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from media8_engine import asset_curator, edit_presets, qa_gate
from media8_engine.api import create_app
from media8_engine.config import Settings


def test_http_editorial_through_html_broll_and_qa(tmp_path, monkeypatch):
    cfg = Settings(
        m8_studio_data=tmp_path / "data",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
    )
    kit = json.loads(
        (Path(__file__).parent / "fixtures/008/cliente-z.json").read_text(
            encoding="utf-8"
        )
    )
    edit_presets.publish(cfg.library_dir, kit)
    captured = {}

    def fake_encode(settings, **params):
        captured.update(params)
        params["dest_path"].write_bytes(b"broll")

    def fake_helper(settings, script, args):
        captured["qa"] = json.loads(args[args.index("--policy") + 1])
        return subprocess.CompletedProcess([], 0, stdout='{"passou":true}', stderr="")

    monkeypatch.setattr(asset_curator, "encode_broll_gop12", fake_encode)
    monkeypatch.setattr(qa_gate, "_run_helper", fake_helper)
    with TestClient(create_app(cfg)) as client:
        common = {"duration": 3, "zooms": [{"t": 1, "volta": True, "duration": 0.2}]}

        def compile_as(id, spec):
            return client.post(f"/v1/projects/{id}/scene-compile", json={"spec": spec})

        assert compile_as("vertical", common).status_code == 422
        assert compile_as("vertical", {"duration": 3}).status_code == 200
        clip = {
            **common,
            "edit_preset": "pulso-3d",
            "brand_kit": "cliente-z",
            "overrides": {
                "broll": {"enabled": True, "min_s": 1, "max_s": 3},
                "qa": {"intentional_silences": [[1, 2]]},
            },
        }
        result = compile_as("horizontal", clip)
        assert result.status_code == 200, result.text
        pro = cfg.projects_dir / "horizontal"
        data = edit_presets.read(pro / "recipe/resolved-config.json")
        e = data["effective"]
        assert (
            e["caption"]["style"] == "behind_subject"
            and e["caption"]["size_px"] == 90
            and e["caption"]["y_px"] == 540
        )
        assert e["camera"]["allow_return"] and e["identity"]["font"] == "PoppinsBold"
        assert 'data-width="1920"' in (pro / "hf/index.html").read_text(
            encoding="utf-8"
        )
        assert '"yoyo":true' in (pro / "hf/index.html").read_text(encoding="utf-8")
        (pro / "ref.mp4").write_bytes(b"asset")
        req = {
            "source_rel_or_abs": "ref.mp4",
            "start": 0,
            "duration": 2,
            "output_name": "ref",
        }
        res = client.post("/v1/projects/horizontal/assets/slice-broll", json=req)
        assert res.status_code == 200, res.text
        assert captured["duration"] == 2 and captured["width"] == 1920
        (pro / "renders").mkdir(exist_ok=True)
        (pro / "renders/final.mp4").write_bytes(b"fake")
        report = client.post("/v1/projects/horizontal/qa", json={})
        assert report.status_code == 200, report.text
        assert report.json()["policy"]["intentional_silences"] == [[1, 2]]
        assert captured["qa"]["canvas"]["width"] == 1920
        patch = {
            **clip,
            "overrides": {
                "identity": {"font": "Arial"},
                "caption": {"style": "discreta"},
            },
        }
        assert compile_as("horizontal", patch).status_code == 422
        updated = compile_as(
            "horizontal", {**patch, "override_reason": "Pedido explícito do editor"}
        )
        assert updated.status_code == 200, updated.text


def test_post_deploy_dry_run():
    script = (
        Path(__file__).resolve().parents[1]
        / "scripts/verify_plano_008/run_post_deploy_suite.py"
    )
    data = json.loads(
        subprocess.check_output(
            [sys.executable, str(script), "--dry-run", "--url", "http://127.0.0.1:0"]
        )
    )
    assert data["calls"] == 0 and "docker pytest -v" in data["steps"]
