import hashlib
import shutil
import subprocess
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from media8_engine import asset_curator, clients, qa_gate, scene_builder, transfer, visual_qa, wave_cutter
from media8_engine.api import create_app
from media8_engine.composition import composition_hash
from media8_engine.config import Settings


def config(tmp_path):
    return Settings(
        m8_studio_data=tmp_path / "studio", jobs_dir=tmp_path / "jobs", state_dir=tmp_path / "state",
        media8_use_nvenc=False, storage_backend="local-ssd", api_key="",
        vendor_helpers_dir=Path(__file__).resolve().parents[1] / "vendor_helpers",
    )


def video(output):
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=180x320:rate=30",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "7",
        "-c:v", "libx264", "-threads", "2", "-c:a", "aac", str(output),
    ], check=True)


def test_five_hot_writers_publish_only_canonical_media(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    root = wave_cutter.init_project_skeleton(cfg, "canonical")
    camera = root / "inbox/camera.mp4"
    video(camera)
    alpha = tmp_path / "satellite.webm"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red@0.5:s=180x320,format=yuva420p",
        "-t", "1", "-c:v", "libvpx-vp9", "-threads", "2", str(alpha),
    ], check=True)
    rendered = alpha.read_bytes()
    remote_requests = []
    audit = {"artifacts": {}, "verdicts": {}}

    async def preview(_cfg, _lock, _root, _clip, _options, _headers, key):
        artifact = {"sha256": "test-preview", "files": {}}
        audit["verdicts"][key] = {"outcome": "approved", "sha256": artifact["sha256"]}
        audit["artifacts"][key] = artifact
        return artifact

    async def background_remover(request):
        remote_requests.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(200, json={"job_id": "previewed"})
        if request.url.path.endswith("/download"):
            return httpx.Response(200, content=rendered)
        return httpx.Response(200, json={"status": "completed"})

    async def fake_renderer(_cfg, _lock, *, output_mp4, **kwargs):
        shutil.copyfile(camera, output_mp4)
        return {"output_mp4": str(output_mp4), "size_bytes": output_mp4.stat().st_size}

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(**kw, transport=httpx.MockTransport(background_remover)))
    monkeypatch.setattr(visual_qa, "state", lambda _: audit)
    monkeypatch.setattr(visual_qa, "preview", preview)
    monkeypatch.setattr(clients, "render_project_via_hf", fake_renderer)
    with TestClient(create_app(cfg)) as client:
        base = "/v1/projects/canonical"
        wave = client.post(base + "/wave-cut", json={"edl_manual": {
            "sources": {"camera": "inbox/camera.mp4"},
            "ranges": [{"id": "a", "source": "camera", "start": 0.3, "end": 6.6, "dry": False}],
            "output": {"width": 180, "height": 320, "fps": 30},
        }})
        assert wave.status_code == 200, wave.text
        cut = root / wave.json()["stored_path"]
        assert cut == root / "hf/assets/cut.mp4" and cut.is_file()
        assert (root / "recipe/cut_timeline.json").is_file()
        assert not (root / "derived/cut.mp4").exists()
        clips = root / "derived/edit/clips"
        assert list(clips.glob("*.flac"))
        assert not list((root / "derived").rglob("*.wav"))

        broll = asset_curator.prepare_broll_asset(cfg, "canonical", source_path=camera, output_name="stock-all",
                                                  width=180)
        sliced = client.post(base + "/assets/slice-broll", json={
            "source_rel_or_abs": "inbox/camera.mp4", "start": 0, "duration": 5, "output_name": "stock-slice",
            "width": 180, "fps": 30,
        })
        assert sliced.status_code == 200, sliced.text
        broll_paths = [broll["stored_path"], sliced.json()["stored_path"]]
        assert all(path.startswith("hf/assets/stock/") for path in broll_paths)
        assert not list((root / "derived/brolls").glob("*"))
        catalog = client.post(base + "/assets/index").json()
        assert {item["stored_path"] for item in catalog["derived_brolls"] if item["role"] == "broll"} == set(broll_paths)

        options = {"output_name": "subject", "start": 0.5, "duration": 1}
        mask = client.post(base + "/cutout", json=options)
        assert mask.status_code == 200, mask.text
        cutout = mask.json()
        assert cutout["stored_path"] == "hf/assets/cutouts/subject.webm"
        assert cutout["source"]["sha256"] == hashlib.sha256(cut.read_bytes()).hexdigest()
        assert cutout["source"]["window"] == [0.5, 1] and cutout["profile"] == "webm-alpha"
        again = client.post(base + "/cutout", json={**options, "output_name": "subject-alias"}).json()
        assert again["cached"] and again["stored_path"] == cutout["stored_path"]
        assert sum(method == "POST" for method, _ in remote_requests) == 1
        assert not list((root / "derived/cutouts").glob("*"))

        draft = {"quality": "draft", "run_qa": False}
        assert client.post(base + "/render", json={**draft, "output_name": "plain.mp4"}).status_code == 200
        mix = client.post(base + "/render", json={**draft, "output_name": "mixed.mp4", "soundtrack_path": str(camera)})
        assert mix.status_code == 200, mix.text
        assert sorted(item.name for item in (root / "renders").iterdir()) == ["mixed.mp4", "plain.mp4"]

    plain = root / "renders/plain.mp4"
    before_volume = plain.stat().st_size
    original_digest = hashlib.sha256(plain.read_bytes()).hexdigest()
    qa = qa_gate.run_portao_qa(cfg, "canonical", video_path=plain, fps=0.5, ajustar_volume=True)
    sheet = root / "renders/portao.png"
    assert qa["folha"] == str(sheet) and sheet.stat().st_size > 0
    assert hashlib.sha256(plain.read_bytes()).hexdigest() != original_digest
    assert not list(root.rglob("*_antes_do_volume*"))
    assert not (root / "hf/renders/portao.png").exists()
    saved = {
        "wave_cut": cut.stat().st_size,
        "broll": sum((root / rel).stat().st_size for rel in broll_paths),
        "cutout": (root / cutout["stored_path"]).stat().st_size,
        "render": camera.stat().st_size * 2,
        "portao": before_volume + sheet.stat().st_size,
    }
    sha_groups = {}
    for path in root.rglob("*"):
        if path.is_file():
            sha_groups.setdefault(hashlib.sha256(path.read_bytes()).hexdigest(), []).append(path.relative_to(root).as_posix())
    for path in (cut.relative_to(root).as_posix(), *broll_paths, cutout["stored_path"], "renders/portao.png"):
        assert not any(path in paths and len(paths) > 1 for paths in sha_groups.values())
    print("hot_bytes_avoided", saved)


def test_legacy_paths_and_locked_compilation(tmp_path):
    cfg = config(tmp_path)
    root = wave_cutter.init_project_skeleton(cfg, "legacy")
    cut = root / "derived/cut.mp4"
    video(cut)
    for relative in ("derived/brolls/stock.mp4", "derived/cutouts/subject.webm", "hf/renders/portao.png"):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(relative.encode())
    locked = root / "hf/compositions/cenas/part.html"
    locked.write_text("<template><div>Locked in Studio</div></template>", encoding="utf-8")
    spec = {"scenes": [{"id": "part", "type": "inline_tag", "start": 0, "end": 7, "locked": True}]}
    result = scene_builder.compile_project_scenes(cfg, "legacy", spec)
    assert result["locked_scenes_preserved"] == ["part"]
    assert 'src="../derived/cut.mp4"' in (root / "hf/index.html").read_text(encoding="utf-8")
    assert wave_cutter.resolve_cut_source(root) == cut
    before = composition_hash(root)
    assert transfer.resolve_download_file(cfg, "legacy", "portao.png", base_subdir="renders")[0] == root / "hf/renders/portao.png"
    assert transfer.resolve_download_file(cfg, "legacy", "hf/assets/cut.mp4")[0] == cut
    indexed = transfer.list_project_files(cfg, "legacy")
    assert {item["role"] for item in indexed["files"] if "role" in item} == {"broll", "cutout"}
    assert before == composition_hash(root)
    assert locked.read_text(encoding="utf-8") == "<template><div>Locked in Studio</div></template>"
    assert not (root / "hf/assets/cut.mp4").exists()
