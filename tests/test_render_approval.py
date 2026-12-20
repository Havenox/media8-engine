import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from media8_engine import visual_qa
from media8_engine.api import create_app
from media8_engine.composition import composition_hash
from media8_engine.config import Settings
from media8_engine.edit_presets import write

BASE = "/v1/projects/demo"
RENDER = BASE + "/render"


@pytest.fixture
def instance(tmp_path, monkeypatch):
    cfg = Settings(state_dir=tmp_path / "state", m8_studio_data=tmp_path / "studio",
                   jobs_dir=tmp_path / "jobs", scheduler_max_render_hf=1, visual_qa_hook_url="",
                   observer_gpu_url="", api_key="")
    root = cfg.projects_dir / "demo"
    (root / "hf").mkdir(parents=True)
    (root / "hf/index.html").write_text("<p>Original</p>", encoding="utf-8")
    write(root / "recipe/project.spec.json", {"scenes": []})
    calls = []

    async def response(request):
        calls.append(request.url.path)
        if request.url.path == "/render/stream":
            return httpx.Response(200, text='data: {"type":"complete","outputUrl":"/renders/demo"}\n')
        return httpx.Response(200, content=b"mp4")

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(**kw, transport=httpx.MockTransport(response)))
    monkeypatch.setattr("media8_engine.qa_gate._validate_delivery", lambda path, **_: None)
    with TestClient(create_app(cfg)) as client:
        yield client, root, calls


def check_conflict(response, code):
    assert response.status_code == 409, response.text
    details = response.json()["detail"]
    assert details["code"] == code
    assert details["studio_url"].endswith("/#project/demo")
    assert len(details["composition_hash"]) == 64
    return details


def approve(client):
    route = BASE + "/approve"
    identity = client.get(route).json()
    body = {"composition_hash": identity["composition_hash"], "approval_note": "Editor: pode renderizar."}
    check_conflict(client.post(route, json=body), "approval_required")
    assert client.post(route, json={**body, "acknowledge_qa_warnings": True}).status_code == 200


def test_rest_mcp_render_and_updated_recipe(instance):
    client, root, calls = instance
    health = client.get("/health").json()
    from media8_engine import ENGINE_VERSION
    assert health["engine_version"] == ENGINE_VERSION
    assert health["min_client_version"] == "1.0.0"
    desired = {"quality": "delivery", "run_qa": False}
    missing = check_conflict(client.post(RENDER + "?async_job=true", json=desired), "approval_required")
    headers = {"Accept": "application/json, text/event-stream"}
    reply = client.post("/mcp/", headers=headers, json={
        "jsonrpc": "2.0", "method": "tools/call", "id": 5,
        "params": {"name": "m8_render_and_qa", "arguments": {"project_id": "demo", "run_qa": False}},
    }).json()["result"]
    mcp = json.loads(reply["content"][0]["text"])
    assert mcp["status_code"] == 409 and mcp["detail"] == missing
    assert not calls
    approve(client)
    done = client.post(RENDER, json=desired)
    assert done.status_code == 200, done.text
    assert done.json()["composition_hash"] == missing["composition_hash"]
    write(root / "recipe/project.spec.json", {"scenes": [{"id": "changed"}]})
    check_conflict(client.post(RENDER, json=desired), "approval_stale")
    approve(client)
    (root / "hf/index.html").write_text("changed again", encoding="utf-8")
    check_conflict(client.post(RENDER, json=desired), "approval_stale")
    assert calls == ["/render/stream", "/renders/demo"]


def test_change_during_scheduler_wait_stops_before_renderer(instance):
    client, root, calls = instance
    held = client.post("/v1/gpu-lock/acquire", json={
        "owner": "test", "service": "hf-renderer", "operation": "occupy", "ttl_sec": 30,
    }).json()
    approve(client)
    ticket = client.post(RENDER + "?async_job=true", json={"run_qa": False})
    assert ticket.status_code == 202, ticket.text
    url = "/v1/jobs/" + ticket.json()["job_id"]
    for _ in range(100):
        job = client.get(url).json()
        if job["status"] == "waiting_resource":
            break
        time.sleep(0.01)
    assert job["status"] == "waiting_resource"
    assert job["composition_hash"] == ticket.json()["composition_hash"]
    (root / "hf/index.html").write_text("changed while the GPU was busy", encoding="utf-8")
    assert client.post("/v1/gpu-lock/release", json={"lease_id": held["lease_id"]}).status_code == 200
    for _ in range(100):
        job = client.get(url).json()
        if job["status"] == "failed":
            break
        time.sleep(0.01)
    assert job["status"] == "failed", job
    assert job["result"]["code"] == "approval_stale"
    assert "composition_changed_in_queue" in job["result"]["message"]
    assert not calls


def test_autopilot_requires_authorization_and_current_visual_qa(instance):
    client, root, calls = instance
    req = {"run_qa": False, "visual_qa_mode": "autopilot"}
    check_conflict(client.post(RENDER, json=req), "autopilot_authorization_required")
    req.update(autopilot_authorized=True)
    check_conflict(client.post(RENDER, json=req), "autopilot_authorization_required")
    req["authorization_note"] = "Editor pediu edição e render final direto."
    check_conflict(client.post(RENDER, json=req), "visual_qa_required")
    capture = root / "frame.png"
    capture.write_bytes(b"visual")
    evidence = visual_qa.register(root, "composition", {"sheet": capture})
    check_conflict(client.post(RENDER, json=req), "visual_qa_blocked")
    assert evidence["composition_hash"] == composition_hash(root)
    done = client.post(BASE + "/visual-qa/verdict", json={
        "revision": evidence["revision"], "artifact_id": evidence["id"], "sha256": evidence["sha256"],
        "outcome": "approved", "severity": "info", "origin": "qa", "confidence": 1, "note": "Legível",
    })
    assert done.status_code == 200, done.text
    assert client.post(RENDER, json=req).status_code == 200
    (root / "hf/index.html").write_text("changed since visual QA", encoding="utf-8")
    check_conflict(client.post(RENDER, json=req), "visual_qa_required")
    assert calls == ["/render/stream", "/renders/demo"]


def test_hash_includes_active_manifest_and_ignores_outputs(tmp_path):
    write(tmp_path / "recipe/resolved-config.json", {"inputs_manifest": "inputs-r2.json"})
    active = tmp_path / "recipe/inputs-r2.json"
    write(active, {"media": "original"})
    write(tmp_path / "hf/assets/settings.json", {"frame": "original"})
    original = composition_hash(tmp_path)
    write(tmp_path / "renders/latest.json", {"ignore": 1})
    write(tmp_path / "hf/.cache/tmp.json", {"ignore": 2})
    write(tmp_path / "recipe/render-approval.json", {"ignore": 3})
    assert composition_hash(tmp_path) == original
    write(active, {"media": "changed"})
    assert composition_hash(tmp_path) != original


def test_async_autopilot_returns_ticket_before_visual_gate_and_replays(instance, monkeypatch):
    import asyncio
    from threading import Event

    client, _, calls = instance
    entered, release = Event(), Event()

    async def gate(*args):
        entered.set()
        assert await asyncio.to_thread(release.wait, 5)

    monkeypatch.setattr(visual_qa, "gate", gate)
    monkeypatch.setattr(visual_qa, "pending_checks", lambda *_: [] if release.is_set() else ["capture"])
    req = {"run_qa": False, "visual_qa_mode": "autopilot"}
    path = RENDER + "?async_job=true&request_id=autopilot"
    try:
        check_conflict(client.post(path, json=req), "autopilot_authorization_required")
        req.update(autopilot_authorized=True, authorization_note="Editor autorizou a entrega automática.")
        accepted = client.post(path, json=req)
        assert accepted.status_code == 202
        ticket = accepted.json()
        assert ticket["composition_hash"]
        assert entered.wait(1) and not calls
        assert client.post(path, json=req).json() == ticket
        assert client.post(path, json={**req, "output_name": "other.mp4"}).json()["detail"]["code"] == "request_conflict"
    finally:
        release.set()
    for _ in range(100):
        job = client.get(ticket["status_url"]).json()
        if job["status"] in ("completed", "failed"):
            break
        time.sleep(0.01)
    assert job["status"] == "completed", job
    assert calls == ["/render/stream", "/renders/demo"]
