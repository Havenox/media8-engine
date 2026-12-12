import asyncio
import base64
import io
import json

import httpx
import pytest
from PIL import Image

from media8_engine import clients, gsap_asset, visual_qa
from media8_engine.checkpoint_plan import compile_metadata
from media8_engine.config import Settings
from media8_engine.scheduler import ResourceScheduler


def compile_plan(marks, *, scenes=(), html="", profile="dom-2d", locked=False):
    return compile_metadata({"scenes": scenes}, {"fps": 30}, 12.0, marks,
                            render_profile=profile, html=html, locked=locked)


def test_static_and_webgl_use_distinct_preroll():
    static = compile_plan({"text": 8.0})
    assert static["windows"] == [{"start_frame": 240, "end_frame": 241}]
    complex = compile_plan({"three": 8.0}, profile="webgl-heavy")
    assert complex["checkpoints"][0]["complexity"] == "complex"
    assert complex["windows"] == [{"start_frame": 180, "end_frame": 241}]


def test_clamp_overlap_and_merge_chronologically():
    a = {"start": 4, "end": 6.5, "html": "<video>"}
    b = {"start": 6, "end": 11, "html": "gsap.timeline()"}
    plan = compile_plan({"late": 10.1, "cut": 6.1, "early": 4.02, "middle": 6.5}, scenes=[a, b])
    assert [row["label"] for row in plan["checkpoints"]] == ["early", "cut", "middle", "late"]
    assert plan["checkpoints"][0]["start_frame"] == 120
    assert plan["checkpoints"][1]["start_frame"] == 153
    assert plan["checkpoints"][2]["start_frame"] == 180
    assert plan["windows"] == [{"start_frame": 120, "end_frame": 122},
                               {"start_frame": 153, "end_frame": 196},
                               {"start_frame": 273, "end_frame": 304}]


def test_unverified_state_requires_full_draft():
    assert compile_plan({"opening": 0}, html="requestAnimationFrame(tick)")["ineligible_reason"]
    assert compile_plan({"opening": 0}, locked=True)["ineligible_reason"]
    assert compile_plan({"opening": 0}, html="<div data-motion-blur>")["ineligible_reason"] == "unverified_subframe_motion_blur"


def test_broll_and_final_checkpoint_snap_to_render_frame_grid():
    markers = visual_qa.checkpoints(
        {"scenes": [{"id": "broll", "start": 57.0, "end": 60.5}]},
        {"fps": 30}, 69.56, caption_time=0.074,
    )
    assert markers == {"opening": 0, "ending": 2086 / 30, "caption": 3 / 30, "broll": 1763 / 30}


def test_legacy_recipe_falls_back_to_full_draft(tmp_path, monkeypatch):
    cfg = Settings(m8_studio_data=tmp_path / "studio")
    root = cfg.projects_dir / "old"
    (root / "recipe").mkdir(parents=True)
    (root / "recipe/visual-checkpoints.json").write_text('{"opening": 0}', encoding="utf-8")

    async def full_draft(*args, **kwargs):
        assert kwargs["quality"] == "draft"
        return {"performance": {"renderer": {"capture_ms": {"totalFrames": 60}}}}

    monkeypatch.setattr(clients, "render_project_via_hf", full_draft)
    monkeypatch.setattr(visual_qa, "contact_sheet", lambda *args, **kwargs: {"id": "recorded"})
    result = asyncio.run(visual_qa.capture_composition(cfg, None, "old", capture_mode="direct_checkpoints"))
    assert result["performance"]["capture_mode"] == "full_draft"
    assert result["performance"]["fallback_reason"] == "legacy_checkpoint_plan_missing"


@pytest.mark.parametrize("changed", [False, True])
def test_default_skips_dense_or_stale_checkpoint_plan(tmp_path, monkeypatch, changed):
    cfg = Settings(m8_studio_data=tmp_path / "studio", visual_qa_capture_mode="direct_checkpoints")
    root = cfg.projects_dir / "dense"
    (root / "recipe").mkdir(parents=True)
    (root / "recipe/visual-checkpoints.json").write_text('{"opening": 0}', encoding="utf-8")
    plan = {"total_frames": 60, "windows": [{"start_frame": 0, "end_frame": 50}], "checkpoints": [],
            "composition_hash": visual_qa.composition_hash(root)}
    (root / "recipe/visual-checkpoint-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    if changed:
        (root / "hf").mkdir()
        (root / "hf/index.html").write_text("edit in Studio", encoding="utf-8")

    async def full_draft(*args, **kwargs):
        assert kwargs["quality"] == "draft"
        return {}

    monkeypatch.setattr(clients, "render_project_via_hf", full_draft)
    monkeypatch.setattr(visual_qa, "contact_sheet", lambda *args, **kwargs: {"id": "recorded"})
    result = asyncio.run(visual_qa.capture_composition(cfg, None, "dense"))
    assert result["performance"]["capture_mode"] == "full_draft"
    assert result["performance"]["fallback_reason"] == (
        "checkpoint_plan_composition_changed" if changed else "checkpoint_windows_cover_timeline"
    )


@pytest.mark.parametrize("failure", ["cancel", "bad_gateway", "missing_worker_ack"])
def test_uncertain_capture_keeps_lease_until_renderer_confirms_exit(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(gsap_asset, "validate_render", lambda *args: None)

    async def run():
        cfg = Settings(m8_studio_data=tmp_path / "studio")
        scheduler = ResourceScheduler(tmp_path)
        entered = asyncio.Event()
        draining = asyncio.Event()
        exited = asyncio.Event()

        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def post(self, *args, **kwargs):
                entered.set()
                if failure == "cancel":
                    await asyncio.Future()
                if failure == "bad_gateway":
                    request = httpx.Request("POST", args[0])
                    return httpx.Response(502, text="upstream disconnected", request=request)
                return httpx.Response(200, json={})

            async def delete(self, *args, **kwargs):
                draining.set()
                await exited.wait()
                return type("Response", (), {"is_success": True, "json": lambda self: {"worker_exited": True}})()

        monkeypatch.setattr(clients.httpx, "AsyncClient", lambda **kwargs: Client())
        capture = asyncio.create_task(clients.capture_checkpoints_via_hf(
            cfg, scheduler, project_hf_dir=cfg.projects_dir / "case/hf", composition_hash="f" * 64,
            plan={}, render_profile="dom-2d",
        ))
        await entered.wait()
        if failure == "cancel":
            capture.cancel()
        await draining.wait()
        assert (await scheduler.status())["active"][0]["service"] == "hf-renderer"
        if failure == "cancel":
            capture.cancel()
            await asyncio.sleep(0)
            assert (await scheduler.status())["active"][0]["service"] == "hf-renderer"
        exited.set()
        expected_error = asyncio.CancelledError if failure == "cancel" else clients.CheckpointCaptureError
        with pytest.raises(expected_error):
            await capture
        assert not (await scheduler.status())["busy"]

    asyncio.run(asyncio.wait_for(run(), 5))


def test_checkpoint_payload_validation_and_label_matching():
    image = io.BytesIO()
    Image.new("RGB", (20, 40)).save(image, format="PNG")
    raw = image.getvalue()
    payload = {"frames": [{"label": "opening", "frame": 0, "png": base64.b64encode(raw).decode()}]}
    plan = {"checkpoints": [{"label": "opening", "frame": 0}]}
    assert visual_qa._checkpoint_pngs(payload, plan, {"width": 20, "height": 40}) == {"opening": raw}
    with pytest.raises(ValueError, match="geometry"):
        visual_qa._checkpoint_pngs(payload, plan, {"width": 40, "height": 20})
    payload["frames"][0]["frame"] = 1
    with pytest.raises(ValueError, match="frame"):
        visual_qa._checkpoint_pngs(payload, plan, {"width": 20, "height": 40})
