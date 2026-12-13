"""Autorização de entrega vinculada à composição exibida ao editor."""

import asyncio
from datetime import UTC, datetime

from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import edit_presets, visual_qa
from .composition import composition_hash
from .recipe import publication


class ApprovalRequest(BaseModel):
    composition_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    approved_by: str = Field(default="editor", min_length=1, max_length=200)
    approval_note: str = Field(min_length=1, max_length=4000)
    acknowledge_qa_warnings: bool = False


def identity(cfg, project_id):
    root = visual_qa.project(cfg, project_id)
    if not (root / "hf/index.html").is_file():
        raise HTTPException(404, "Projeto sem composição compilada")
    return {
        "composition_hash": composition_hash(root),
        "revision": visual_qa.revision(root),
        "studio_url": f"{cfg.hf_studio_url.rstrip('/')}/#project/{project_id}",
    }


def conflict(code, state, pending, message):
    return HTTPException(409, {
        "code": code, "message": message, **state, "qa_pending": pending,
    })


def approve(cfg, project_id, request: ApprovalRequest):
    root = visual_qa.project(cfg, project_id)
    if not request.approval_note.strip() or not request.approved_by.strip():
        raise HTTPException(422, "Informe o autor e a nota de aprovação")
    with publication(root):
        state = identity(cfg, project_id)
        pending = visual_qa.pending_checks(root, state["composition_hash"])
        if request.composition_hash != state["composition_hash"]:
            raise conflict("approval_stale", state, pending, "A composição mudou. Revise a versão atual no Studio.")
        if pending and not request.acknowledge_qa_warnings:
            raise conflict("approval_required", state, pending, "Confirme explicitamente as pendências de QA.")
        record = {
            **request.model_dump(), **state, "approved_at": datetime.now(UTC).isoformat(),
            "acknowledged_warnings": pending,
        }
        edit_presets.write(root / "recipe/render-approval.json", record)
        return record


async def prepare(cfg, project_id, *, quality, mode, authorized, note, state=None, defer_capture=False):
    if quality == "draft":
        return None, []
    state = state or await asyncio.to_thread(identity, cfg, project_id)
    root = visual_qa.project(cfg, project_id)
    pending = visual_qa.pending_checks(root, state["composition_hash"])
    if mode == "review":
        path = root / "recipe/render-approval.json"
        if not path.exists():
            raise conflict("approval_required", state, pending, "A revisão aguarda aprovação do editor no HyperFrames Studio.")
        record = edit_presets.read(path)
        if any(record.get(key) != state[key] for key in ("composition_hash", "revision")):
            raise conflict("approval_stale", state, pending, "A composição mudou. Revise e aprove novamente no Studio.")
        if set(pending) - set(record.get("acknowledged_warnings", [])):
            raise conflict("approval_required", state, pending, "Há novas pendências de QA para o editor revisar.")
    elif mode != "autopilot" or not authorized or not (note or "").strip():
        raise conflict("autopilot_authorization_required", state, pending, "Informe a autorização explícita do editor para autopilot.")
    elif pending and not defer_capture:
        try:
            await visual_qa.gate(cfg, project_id, "autopilot", state["composition_hash"])
        except ValueError:
            pending = visual_qa.pending_checks(root, state["composition_hash"])
            code = "visual_qa_required" if visual_qa.COMPOSITION_MISSING in pending else "visual_qa_blocked"
            raise conflict(code, state, pending, "O autopilot exige Visual QA válido para a composição atual.") from None
        pending = visual_qa.pending_checks(root, state["composition_hash"])
        if pending:
            raise conflict("visual_qa_blocked", state, pending, "A composição ainda tem pendências de QA.")
    return state, pending


async def revalidate(cfg, project_id, expected, *, mode):
    state = await asyncio.to_thread(identity, cfg, project_id)
    if any(state[key] != expected[key] for key in ("composition_hash", "revision")):
        pending = visual_qa.pending_checks(visual_qa.project(cfg, project_id), state["composition_hash"])
        raise conflict("approval_stale", state, pending, "composition_changed_in_queue: revise a nova composição no Studio.")
    return await prepare(cfg, project_id, quality="delivery", mode=mode, authorized=True,
                         note="Autorização verificada na submissão", state=state)
