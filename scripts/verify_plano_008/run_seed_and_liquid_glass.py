import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from maintenance import create_fixture, emit, ephemeral_projects, http, parser, render


def frame(path):
    return subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            "0.5",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            "scale=320:180",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout


def main():
    args = parser("glass")
    if args.dry_run:
        return
    with ephemeral_projects(args):
        run(args)


def run(args):
    manifest = args.client_dir / "skill-packages/library-seed.json"
    expected = {
        p["id"] for p in json.loads(manifest.read_text(encoding="utf-8"))["packages"]
    }
    if len(expected) != 8:
        raise ValueError("Seed deve conter oito skills")
    env = {**os.environ, "M8_ENGINE_URL": args.url}
    runs = []
    for _ in range(2):
        proc = subprocess.run(
            [
                sys.executable,
                str(args.client_dir / "m8.py"),
                "skills-seed",
                "--manifest",
                str(manifest),
            ],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        runs.append(json.loads(proc.stdout))
    if not all(x.get("already_installed") for x in runs[1]["installed"]):
        raise ValueError("Seed não idempotente")
    if not expected <= {s["id"] for s in http(args, "/v1/library/skills")["skills"]}:
        raise ValueError("Catálogo incompleto")
    project, folder, index, snapshot = create_fixture(args, "apple-liquid-glass")
    second, other, _, _ = create_fixture(args, "apple-liquid-glass")
    (other / "hf/index.html").write_text(
        index.replace(
            'document.querySelector("#card"))',
            'document.querySelector("#card"),{refract:false})',
        ),
        encoding="utf-8",
    )
    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(render, args, p, "glass.mp4") for p in (project, second)]
        rendered = [f.result() for f in jobs]
    left, right = [frame(p / "renders/glass.mp4") for p in (folder, other)]
    if len(left) != 320 * 180 * 3 or len(right) != len(left):
        raise ValueError("Frame de evidência inválido")
    # Destacar o contorno interno do cartão, excluindo o texto central.
    edge = [
        (y * 320 + x) * 3 + c
        for y in range(20, 160)
        for x in range(25, 295)
        for c in range(3)
        if x < 53 or x > 266 or y < 40 or y > 139
    ]
    difference = sum(abs(left[i] - right[i]) for i in edge) / len(edge)
    if difference < 0.5:
        raise ValueError("Refração indistinguível nas bordas")
    runtime = folder / "hf/assets/skills/apple-liquid-glass/1.0.0/liquid-glass.js"
    gsap = folder / "hf/assets/gsap.min.js"
    before = hashlib.sha256(runtime.read_bytes()).hexdigest()
    gsap_hash = hashlib.sha256(gsap.read_bytes()).hexdigest()
    for tier in ("WARM", "HOT"):
        http(
            args,
            "/v1/projects/" + project + "/storage/transition",
            {"target_tier": tier},
        )
    if (
        runtime.is_symlink()
        or hashlib.sha256(runtime.read_bytes()).hexdigest() != before
    ):
        raise ValueError("Runtime não sobreviveu à restauração")
    if gsap.is_symlink() or hashlib.sha256(gsap.read_bytes()).hexdigest() != gsap_hash:
        raise ValueError("GSAP local alterado na restauração do RustFS")
    render(args, project, "restored.mp4")
    emit(
        args,
        {
            "projects": [project, second],
            "difference": difference,
            "seed_snapshot": snapshot,
            "runtime_hash": before,
            "gsap_sha256": gsap_hash,
            "renders": rendered,
            "seed": runs,
        },
    )


if __name__ == "__main__":
    main()
