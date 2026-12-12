"""Evidências visuais e pareceres vinculados à revisão do projeto."""

import asyncio
import base64
import hashlib
import io
import json
from math import ceil
import subprocess
from pathlib import Path
from time import perf_counter
from typing import Literal
from uuid import uuid4

import httpx
from PIL import Image, ImageDraw
from pydantic import Field

from . import edit_presets as store
from .composition import composition_hash
from .editorial_schema import Closed, asset, check
from .recipe import publication
from .ref_profiles import sha


class Verdict(Closed):
    revision: int = Field(ge=1)
    artifact_id: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    outcome: Literal["approved", "rejected", "inconclusive"]
    severity: Literal["info", "warning", "critical"]
    origin: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    note: str = Field(min_length=1)
    adjustment: dict | None = None


def project(cfg, project_id):
    import re

    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", project_id):
        raise ValueError("ID de projeto inválido")
    return cfg.projects_dir / project_id


def revision(root):
    path = root / "recipe/resolved-config.json"
    return store.read(path)["revision"] if path.exists() else 1


def state(root):
    path = root / "recipe/visual-qa.json"
    return (
        store.read(path)
        if path.exists()
        else {"artifacts": {}, "verdicts": {}, "history": [], "rounds": {}}
    )


def register(root, kind, files, **metadata):
    paths = {
        name: {"path": path.relative_to(root).as_posix(), "sha256": sha(path)}
        for name, path in files.items()
    }
    record = {
        "id": metadata.pop("id", uuid4().hex),
        "checkpoint": kind,
        "revision": revision(root),
        "files": paths,
        **metadata,
    }
    if kind == "composition" and "composition_hash" not in record:
        record["composition_hash"] = composition_hash(root)
    record["sha256"] = hashlib.sha256(
        json.dumps(paths, sort_keys=True).encode()
    ).hexdigest()
    with publication(root):
        data = state(root)
        data["artifacts"][record["id"]] = record
        store.write(root / "recipe/visual-qa.json", data)
    return record


def report(cfg, project_id):
    return _report(project(cfg, project_id))


def _report(root):
    data = state(root)
    n = revision(root)
    artifacts = [r for r in data["artifacts"].values() if r["revision"] == n]
    compositions = [r for r in artifacts if r["checkpoint"] == "composition"]
    artifacts = [
        r for r in artifacts if r["checkpoint"] != "composition"
    ] + compositions[-1:]
    return {
        "revision": n,
        "artifacts": artifacts,
        "verdicts": data["verdicts"],
        "attempt": data["rounds"].get(str(n), 0),
    }


def verdict(cfg, project_id, body):
    decision = check(Verdict, body, "/verdict").model_dump()
    root = project(cfg, project_id)
    with publication(root):
        data = state(root)
        record = data["artifacts"].get(decision["artifact_id"])
        n = revision(root)
        if (
            not record
            or record["revision"] != n
            or decision["revision"] != n
            or record["sha256"] != decision["sha256"]
        ):
            raise ValueError("Parecer obsoleto")
        for item in record["files"].values():
            if sha(asset(root, item["path"])) != item["sha256"]:
                raise ValueError("Evidência alterada após a captura")
        attempt = data["rounds"].get(str(n), 0)
        change = decision["adjustment"]
        last = data["verdicts"].get(record["id"])
        if change:
            scenes = (
                store.read(root / "recipe/project.spec.json").get("scenes", [])
                if (root / "recipe/project.spec.json").is_file()
                else []
            )
            scene = next((s for s in scenes if s["id"] == change.get("scene")), None)
            if (
                not scene
                or scene.get("locked")
                or set(change) - {"scene", "mask", "caption", "broll"}
            ):
                raise ValueError("Ajuste fora de cena desbloqueada")
            if attempt >= cfg.visual_qa_max_rounds or (
                last
                and last.get("adjustment") == change
                and last["outcome"] == decision["outcome"]
            ):
                raise ValueError("Orçamento de revisão esgotado ou ajuste repetido")
            attempt += 1
            data["rounds"][str(n)] = attempt
        if (
            change
            and decision["outcome"] != "approved"
            and record["checkpoint"] == "composition"
        ):
            from .scene_builder import compile_project_scenes

            spec = store.read(root / "recipe/project.spec.json")
            fields = change.get("caption", {})
            broll = change.get("broll", {})
            if (
                not isinstance(fields, dict)
                or not isinstance(broll, dict)
                or set(fields)
                - {"hide_captions", "headline_font_px", "headline_top_px"}
                or set(broll) - {"broll_src", "broll_position"}
                or change.get("mask")
            ):
                raise ValueError("Ajuste automático inválido para composição")
            if "broll_src" in broll:
                path = asset(root / "hf", broll["broll_src"])
                if not path.is_file():
                    raise ValueError("B-roll ausente")
            for scene_spec in spec["scenes"]:
                if scene_spec["id"] == change["scene"]:
                    scene_spec.update(fields)
                    scene_spec.update(broll)
            compiled = compile_project_scenes(cfg, project_id, spec)
            data["rounds"][str(compiled["revision"])] = attempt
            decision["next_revision"] = compiled["revision"]
        decision.update(checkpoint=record["checkpoint"], attempt=attempt)
        data["verdicts"][record["id"]] = decision
        data["history"].append(decision)
        store.write(root / "recipe/visual-qa.json", data)
        return decision


async def preview(cfg, lock, root, clip, config, headers, key):
    directory = root / "recipe/visual-qa" / str(revision(root)) / key
    png = directory / "mask.png"
    original = directory / "original.png"
    directory.mkdir(parents=True, exist_ok=True)
    base = cfg.bgr_url.rstrip("/")
    async with lock.hold("media8-engine", "background-remover", "mask-preview:" + key):
        async with httpx.AsyncClient(timeout=90) as client:
            metadata = {}
            for route, dest in (("frame", original), ("mask/preview", png)):
                with clip.open("rb") as source:
                    rsp = await client.post(
                        base + "/v1/" + route,
                        files={"file": (clip.name, source, "video/mp4")},
                        data={"config": json.dumps(config)},
                        headers=headers,
                    )
                rsp.raise_for_status()
                dest.write_bytes(rsp.content)
                with Image.open(dest) as image:
                    image.verify()
                if route == "mask/preview":
                    metadata = {
                        name: rsp.headers.get(name)
                        for name in (
                            "X-Segmenter-Used",
                            "X-Prompts-Used",
                            "X-Mask-Area-Pct",
                        )
                    }
    return register(
        root,
        "mask",
        {"overlay": png, "original": original},
        id=key,
        headers=metadata,
        selection=config,
    )


def checkpoints(spec, events, duration, caption_time=None):
    fps = events["fps"]
    last_frame = max(0, ceil(duration * fps - 1e-7) - 1)
    result = {"opening": 0.0, "ending": last_frame / fps}
    if caption_time is not None:
        # Sample inside the cue on the rendered CFR grid, past its start edge.
        result["caption"] = caption_time
    has_three = any("threejs-scene-motion" in str(value) for value in spec.get("skills", []))
    for sc in spec.get("scenes", []):
        source = str(sc.get("html", "")).lower()
        middle = (sc["start"] + sc["end"]) / 2
        if sc.get("type") == "split_3_layer":
            result.setdefault("split", middle)
        if "webglrenderer" in source or "threejs-scene-motion" in source or (has_three and sc.get("type") == "custom_html"):
            result.setdefault("webgl-motion", middle)
        if "broll" in sc.get("id", "") or "b-roll" in source:
            result.setdefault("broll", middle)
    for motion in spec.get("motion_instances", []):
        if isinstance(motion.get("at"), (int, float)):
            result.setdefault("motion", motion["at"] + 0.5)
    for item in events.get("bindings", []):
        if item["instance"].startswith("text-behind"):
            result.setdefault("occlusion", item["start_frame"] / fps)
    return {label: min(last_frame, max(0, ceil(seconds * fps - 1e-7))) / fps
            for label, seconds in result.items()}


def contact_sheet(root, markers, capture, *, expected_hash=None):
    directory = root / "recipe/visual-qa" / str(revision(root)) / uuid4().hex
    directory.mkdir(parents=True)
    sheet = Image.new("RGB", (600, ((len(markers) + 2) // 3) * 148), "#10141c")
    draw = ImageDraw.Draw(sheet)
    files = {}
    for index, (label, seconds) in enumerate(markers.items()):
        out = directory / (label + ".png")
        capture(seconds, out)
        with Image.open(out) as img:
            img.thumbnail((192, 116))
            x, y = index % 3 * 200, index // 3 * 148
            sheet.paste(img, (x + (200 - img.width) // 2, y))
            draw.text((x + 5, y + 122), f"{label}  {seconds:.3f}s", fill="white")
        files[label] = out
    path = directory / "contact-sheet.png"
    sheet.save(path)
    files["sheet"] = path
    current_hash = composition_hash(root)
    if expected_hash is not None and current_hash != expected_hash:
        raise ValueError("Composição mudou durante a captura")
    return register(root, "composition", files, timestamps=markers, composition_hash=current_hash)


COMPOSITION_MISSING = "Composição sem evidência de legibilidade para o hash atual"


def pending_checks(root, expected_hash):
    current = _report(root)
    pending = []
    if not any(
        a["checkpoint"] == "composition" and a.get("composition_hash") == expected_hash
        for a in current["artifacts"]
    ):
        pending.append(COMPOSITION_MISSING)
    for a in current["artifacts"]:
        decision = current["verdicts"].get(a["id"], {})
        if (
            decision.get("sha256") != a["sha256"]
            or decision.get("revision") != current["revision"]
            or decision.get("outcome") != "approved"
            or any(
                not (root / f["path"]).exists() or sha(root / f["path"]) != f["sha256"]
                for f in a["files"].values()
            )
        ):
            pending.append(a["id"])
    return pending


async def gate(cfg, project_id, mode, expected_hash=None):
    if mode not in ("review", "autopilot"):
        raise ValueError("Modo de QA visual inválido")
    root = project(cfg, project_id)
    expected_hash = expected_hash or composition_hash(root)
    pending = pending_checks(root, expected_hash)
    if pending and mode == "autopilot" and cfg.visual_qa_hook_url:
        headers = (
            {"Authorization": "Bearer " + cfg.visual_qa_hook_token}
            if cfg.visual_qa_hook_token
            else {}
        )
        async with httpx.AsyncClient(timeout=45) as client:
            response = await client.post(
                cfg.visual_qa_hook_url,
                json={"project_id": project_id, **report(cfg, project_id)},
                headers=headers,
            )
            response.raise_for_status()
            for item in response.json()["verdicts"]:
                verdict(cfg, project_id, item)
        pending = pending_checks(root, expected_hash)
    if pending and mode == "autopilot":
        raise ValueError("QA visual requer revisão humana: " + ", ".join(pending))
    return pending


async def capture_composition(cfg, scheduler, project_id, *, capture_mode=None):
    from tempfile import TemporaryDirectory

    from . import clients
    from .job_queue import current_job
    from .recipe import resolve_project

    root = project(cfg, project_id)
    markers = store.read(root / "recipe/visual-checkpoints.json")
    expected = revision(root)
    expected_hash = await asyncio.to_thread(composition_hash, root)
    requested_mode = capture_mode or cfg.visual_qa_capture_mode
    mode = "full_draft"
    fallback = None
    total_start = perf_counter()
    with TemporaryDirectory() as temp:
        mp4 = Path(temp) / "inspection.mp4"
        renderer = {}
        payloads = {}
        plan = None
        if requested_mode == "direct_checkpoints":
            plan_path = root / "recipe/visual-checkpoint-plan.json"
            try:
                plan = store.read(plan_path)
            except FileNotFoundError:
                fallback = "legacy_checkpoint_plan_missing"
            except (OSError, ValueError):
                fallback = "invalid_checkpoint_plan"
            if plan is not None:
                if not isinstance(plan, dict) or not {"windows", "checkpoints", "total_frames"} <= plan.keys():
                    fallback, plan = "invalid_checkpoint_plan", None
                else:
                    fallback = plan.get("ineligible_reason")
                    if not fallback and plan.get("composition_hash") != expected_hash:
                        fallback = "checkpoint_plan_composition_changed"
            if plan and capture_mode is None and not fallback:
                try:
                    planned_frames = sum(window["end_frame"] - window["start_frame"] for window in plan["windows"])
                    if planned_frames >= 0.75 * plan["total_frames"]:
                        fallback = "checkpoint_windows_cover_timeline"
                except (KeyError, TypeError):
                    fallback, plan = "invalid_checkpoint_plan", None
            if plan and not fallback:
                resolved = resolve_project(cfg, project_id)
                canvas = resolved["effective"]["canvas"]
                try:
                    if {p["label"]: p["seconds"] for p in plan["checkpoints"]} != markers or not cfg.media8_use_nvenc:
                        raise clients.CheckpointCaptureError("checkpoint_plan_incompatible")
                    result = await clients.capture_checkpoints_via_hf(
                        cfg, scheduler, project_hf_dir=root / "hf", composition_hash=expected_hash,
                        plan=plan, render_profile=resolved["render_profile"],
                    )
                    payloads = await asyncio.to_thread(_checkpoint_pngs, result, plan, canvas)
                    mode = "direct_checkpoints"
                    renderer = {"performance": {"renderer": result["performance"]}}
                except (clients.CheckpointCaptureError, TypeError, ValueError, KeyError, OSError, SyntaxError) as exc:
                    fallback = str(exc) if isinstance(exc, clients.CheckpointCaptureError) else "invalid_checkpoint_artifact"
        if mode == "full_draft":
            renderer = await clients.render_project_via_hf(
                cfg, scheduler, project_hf_dir=root / "hf", output_mp4=mp4,
                quality="draft", gpu=cfg.media8_use_nvenc,
            )

        checkpoint_seconds = []

        def capture(seconds, dest):
            started = perf_counter()
            if mode == "direct_checkpoints":
                dest.write_bytes(payloads[dest.stem])
                checkpoint_seconds.append(perf_counter() - started)
                return
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-ss",
                    str(seconds),
                    "-i",
                    str(mp4),
                    "-frames:v",
                    "1",
                    str(dest),
                ],
                check=True,
                capture_output=True,
            )
            checkpoint_seconds.append(perf_counter() - started)

        if revision(root) != expected:
            raise ValueError("Receita mudou durante a captura")
        execution = current_job.get()
        if execution is not None:
            execution.checkpoint()
        started = perf_counter()
        result = await asyncio.to_thread(contact_sheet, root, markers, capture, expected_hash=expected_hash)
        wall = perf_counter() - started
        runtime = (renderer or {}).get("performance", {}).get("renderer", {})
        total = plan["total_frames"] if plan else runtime.get("capture_ms", {}).get("totalFrames")
        result["performance"] = {
            **(renderer or {}).get("performance", {}),
            "capture_mode": mode, "requested_mode": requested_mode, "fallback_reason": fallback,
            "timeline_frames": total, "simulated_frames": runtime.get("simulated_frames", total),
            "rasterized_frames": runtime.get("rasterized_frames", total),
            "captured_frames": len(markers), "wall_sec": perf_counter() - total_start,
            "preroll": plan["checkpoints"] if mode == "direct_checkpoints" else [],
            "checkpoints": {"each_sec": checkpoint_seconds, "extract_sec": sum(checkpoint_seconds),
                            "sheet_and_evidence_sec": max(0.0, wall - sum(checkpoint_seconds))},
        }
        return result


def _checkpoint_pngs(result, plan, canvas):
    expected = {row["label"]: row["frame"] for row in plan["checkpoints"]}
    if len(result["frames"]) != len(expected):
        raise ValueError("unexpected_checkpoint_count")
    data = {}
    for frame in result["frames"]:
        label = frame["label"]
        if label in data or expected[label] != frame["frame"] or len(frame["png"]) > 16_000_000:
            raise ValueError("unexpected_checkpoint_frame")
        encoded = base64.b64decode(frame["png"], validate=True)
        with Image.open(io.BytesIO(encoded)) as image:
            if image.format != "PNG" or image.size != (canvas["width"], canvas["height"]):
                raise ValueError("unexpected_checkpoint_geometry")
            image.verify()
        data[label] = encoded
    return data
