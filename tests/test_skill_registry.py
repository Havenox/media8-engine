import asyncio
import json
import shutil
from pathlib import Path

import pytest
from media8_engine import skill_registry as skills
from media8_engine.config import Settings
from media8_engine.edit_presets import write
from media8_engine.scheduler import ResourceScheduler
from media8_engine import storage_manager


def package(root, id="demo"):
    root.mkdir(parents=True)
    for folder in ("runtime", "references", "examples"):
        (root / folder).mkdir()
    for path, text in {
        "LICENSE": "MIT",
        "m8-bridge.md": "HyperFrames offline seek(t) locked gpu-lock",
        "SKILL.md": "Leia o indicador.",
        "runtime/indicator.js": "export function value(frame){return frame/24;}",
        "examples/test.html": "<html><head></head><body>Exemplo</body></html>",
    }.items():
        (root / path).write_text(text, encoding="utf-8")
    doc = {
        "schema_version": 1,
        "id": id,
        "version": "1.0.0",
        "summary": "Indicador",
        "tags": ["demo"],
        "origin": {"author": "test", "license": "MIT"},
        "instructions": "SKILL.md",
        "bridge": "m8-bridge.md",
        "host_scripts_policy": "disabled",
        "render_profile": "dom-2d",
        "inputs_schema": {"type": "object", "additionalProperties": False},
        "runtime_files": [
            {
                "path": "runtime/indicator.js",
                "sha256": skills.sha(root / "runtime/indicator.js"),
            }
        ],
        "references": [],
        "examples": ["examples/test.html"],
    }
    write(root / "manifest.json", doc)
    return doc


def test_install_publish_once_and_mount_roundtrip(tmp_path):
    cfg = Settings(
        m8_studio_data=tmp_path / "studio",
        state_dir=tmp_path / "state",
        storage_backend="local-ssd",
    )
    folder = tmp_path / "skill"
    package(folder)
    scheduler = ResourceScheduler(cfg.state_dir, max_render_hf=2)
    calls = []

    async def render(
        cfg, resource, *, project_hf_dir, output_mp4, render_profile, **kwargs
    ):
        async with resource.hold(
            "test", "hf-renderer", "validation", render_profile=render_profile
        ):
            calls.append((await resource.status())["active"][0])
            assert "connect-src 'none'" in (project_hf_dir / "index.html").read_text(
                encoding="utf-8"
            )
            output_mp4.write_bytes(b"fake-render")

    source = {"path": str(folder), "approve_bridge": True}

    async def exercise():
        a, b = await asyncio.gather(
            *(skills.install(cfg, scheduler, source, render=render) for _ in range(2))
        )
        assert a["sha256"] == b["sha256"] and (
            a.get("already_installed") or b.get("already_installed")
        )
        (folder / "SKILL.md").write_text("New")
        with pytest.raises(ValueError, match="Colisão"):
            await skills.install(cfg, scheduler, source, render=render)

    asyncio.run(exercise())
    assert len(calls) == 1
    assert set(skills.listing(cfg)[0]) == {
        "id",
        "version",
        "summary",
        "tags",
        "render_profile",
    }
    project = cfg.projects_dir / "copy"
    assert (
        skills.mount(cfg, project / "hf", [{"ref": "demo@1.0.0", "inputs": {}}])
        == "dom-2d"
    )
    out = project / "hf/assets/skills/demo/1.0.0/indicator.js"
    old = out.read_bytes()
    shutil.rmtree(cfg.library_dir / "skills" / "demo")
    storage_manager.transition_tier(cfg, "copy", "WARM")
    storage_manager.transition_tier(cfg, "copy", "HOT")
    assert not skills.link(out) and out.read_bytes() == old


@pytest.mark.parametrize(
    "change",
    [
        "Date.now()",
        "performance.now()",
        "new THREE.Clock()",
        "requestAnimationFrame(tick)",
        "fetch('remote')",
        "https://cdn.example.org/lib.js",
    ],
)
def test_runtime_policy(tmp_path, change):
    doc = package(tmp_path / "p")
    p = tmp_path / "p/runtime/indicator.js"
    p.write_text(change)
    doc["runtime_files"][0]["sha256"] = skills.sha(p)
    write(tmp_path / "p/manifest.json", doc)
    with pytest.raises(ValueError):
        skills.validate(tmp_path / "p")


@pytest.mark.parametrize(
    "bad",
    [
        "../bad.js",
        "C:/bad.js",
        "scripts/pre.py",
        "object-separation",
        "floating",
        "hooks",
    ],
)
def test_package_boundaries(tmp_path, bad):
    doc = package(tmp_path / "p")
    if bad == "object-separation":
        doc["id"] = bad
    elif bad == "floating":
        doc["origin"] = {
            "git": "https://example.org/repo",
            "commit": "main",
            "license": "MIT",
        }
    elif bad == "hooks":
        doc["host_scripts_policy"] = "enabled"
    else:
        doc["runtime_files"][0]["path"] = bad
    write(tmp_path / "p/manifest.json", doc)
    with pytest.raises(ValueError):
        skills.validate(tmp_path / "p")


def test_render_admission_drains_and_restores(tmp_path):
    async def scenario():
        scheduler = ResourceScheduler(
            tmp_path, max_render_hf=2, webgl_extra_ram_mb=512, webgl_timeout_sec=7777
        )
        first = await scheduler.acquire("test", "hf-renderer", "one")
        second = await scheduler.acquire("test", "hf-renderer", "two")

        async def heavy():
            async with scheduler.hold(
                "test", "hf-renderer", "heavy", render_profile="webgl-heavy"
            ) as lease:
                assert (
                    lease.ram_mb == 768 and lease.expires_at - lease.acquired_at == 7777
                )
                status = await scheduler.status()
                assert len(status["active"]) == status["render_hf_effective"] == 1
                raise ValueError("capture failed")

        task = asyncio.create_task(heavy())
        await asyncio.sleep(0)
        light = asyncio.create_task(scheduler.acquire("test", "hf-renderer", "three"))
        await scheduler.release(first.lease_id)
        await asyncio.sleep(0.01)
        assert not light.done() and not task.done()
        await scheduler.release(second.lease_id)
        with pytest.raises(ValueError, match="capture failed"):
            await task
        await scheduler.release((await light).lease_id)
        assert (await scheduler.status())["render_hf_effective"] == 2
        active = await scheduler.acquire("t", "hf-renderer", "active")
        pending = asyncio.create_task(
            scheduler.acquire(
                "t", "hf-renderer", "cancel", render_profile="webgl-heavy"
            )
        )
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert (await scheduler.status())["render_hf_effective"] == 2
        await scheduler.release(active.lease_id)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "script", ["run_seed_and_liquid_glass.py", "run_webgl_heavy_benchmark.py"]
)
def test_verification_scripts_offline(script):
    import subprocess, sys

    cmd = [
        sys.executable,
        str(Path(__file__).resolve().parents[1] / "scripts/verify_plano_008" / script),
        "--dry-run",
        "--url",
        "http://127.0.0.1:0",
    ]
    report = json.loads(subprocess.check_output(cmd))
    assert report["calls"] == 0 and report["steps"]
