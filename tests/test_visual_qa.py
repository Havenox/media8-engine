import asyncio

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from media8_engine import visual_qa as qa
from media8_engine.api import create_app
from media8_engine.config import Settings
from media8_engine.edit_presets import write


def test_checkpoints_review_autopilot_stale_and_budget(tmp_path):
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        jobs_dir=tmp_path / "jobs",
        state_dir=tmp_path / "state",
    )
    p = cfg.projects_dir / "demo"
    write(
        p / "recipe/project.spec.json",
        {"scenes": [{"id": "free"}, {"id": "locked", "locked": True}]},
    )

    def capture(t, path):
        Image.new("RGB", (64, 32), (19, int(t * 10), 70)).save(path)

    markers = qa.checkpoints(
        {"scenes": [{"type": "split_3_layer", "start": 1, "end": 3}]},
        {
            "fps": 24,
            "bindings": [{"instance": "text-behind-subject", "start_frame": 36}],
        },
        4,
        0.25,
    )
    assert set(markers) == {"opening", "ending", "split", "caption", "occlusion"}
    first = qa.contact_sheet(p, markers, capture)
    with TestClient(create_app(cfg)) as client:
        base = "/v1/projects/demo/visual-qa"
        assert (
            client.get(base + "/artifacts").json()["artifacts"][0]["id"] == first["id"]
        )
        assert client.get(
            base + "/artifacts/" + first["id"] + "/sheet"
        ).content.startswith(b"\x89PNG")
        review = asyncio.run(qa.gate(cfg, "demo", "review"))
        assert first["id"] in review
        with pytest.raises(ValueError, match="revisão humana"):
            asyncio.run(qa.gate(cfg, "demo", "autopilot"))
        body = {
            "revision": 1,
            "artifact_id": first["id"],
            "sha256": first["sha256"],
            "outcome": "approved",
            "confidence": 1,
            "severity": "info",
            "origin": "test",
            "note": "Aprovada",
        }
        assert (
            client.post(base + "/verdict", json={**body, "revision": 2}).status_code
            == 409
        )
        assert (
            client.post(
                base + "/verdict",
                json={**body, "adjustment": {"scene": "locked", "caption": {}}},
            ).status_code
            == 409
        )
        for size in (32, 33):
            assert (
                client.post(
                    base + "/verdict",
                    json={
                        **body,
                        "adjustment": {"scene": "free", "caption": {"size_px": size}},
                    },
                ).status_code
                == 200
            )
        assert (
            client.post(
                base + "/verdict",
                json={
                    **body,
                    "adjustment": {"scene": "free", "caption": {"size_px": 34}},
                },
            ).status_code
            == 409
        )
        assert not asyncio.run(qa.gate(cfg, "demo", "autopilot"))
        write(p / "recipe/resolved-config.json", {"revision": 2})
        assert client.post(base + "/verdict", json=body).status_code == 409


def test_mask_png_saved_under_scheduler(tmp_path, monkeypatch):
    import io

    import httpx

    from media8_engine.scheduler import ResourceScheduler

    cfg = Settings(m8_studio_data=tmp_path / "studio", state_dir=tmp_path / "state")
    clip = tmp_path / "sample.mp4"
    clip.write_bytes(b"fake")
    root = cfg.projects_dir / "demo"
    scheduler = ResourceScheduler(cfg.state_dir)
    calls = []

    async def handler(req):
        assert (await scheduler.status())["active"][0][
            "service"
        ] == "background-remover"
        calls.append(req.url.path)
        stream = io.BytesIO()
        Image.new("RGB", (4, 4), "red").save(stream, format="PNG")
        return httpx.Response(
            200, content=stream.getvalue(), headers={"X-Mask-Area-Pct": "51"}
        )

    real = httpx.AsyncClient
    monkeypatch.setattr(
        qa.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
    )
    artifact = asyncio.run(
        qa.preview(cfg, scheduler, root, clip, {"prompts": []}, {}, "test")
    )
    assert calls == ["/v1/frame", "/v1/mask/preview"]
    assert artifact["headers"]["X-Mask-Area-Pct"] == "51"
    assert all((root / f["path"]).is_file() for f in artifact["files"].values())
