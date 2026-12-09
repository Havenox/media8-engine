"""Utilitários de ensaio na janela autorizada, com projetos descartáveis exclusivos."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from uuid import uuid4

TITLES = {
    "glass": [
        "instalar as oito skills duas vezes",
        "comparar render com e sem refração",
        "validar portabilidade HOT/WARM/HOT",
    ],
    "benchmark": [
        "aquecer cena r186",
        "medir três capturas exclusivas",
        "validar admissão concorrente",
    ],
}


def parser(kind):
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--url", default="http://127.0.0.1:8780")
    p.add_argument("--studio-dir", type=Path)
    p.add_argument("--client-dir", type=Path)
    p.add_argument("--report", type=Path)
    p.add_argument("--renderer-container", default="hf-renderer")
    args = p.parse_args()
    if args.dry_run:
        print(json.dumps({"mode": "dry-run", "steps": TITLES[kind], "calls": 0}))
        return args
    if (
        not args.client_dir
        or not (args.client_dir / "skill-packages/library-seed.json").is_file()
        or not args.studio_dir
        or not args.studio_dir.is_dir()
    ):
        p.error("Informe --client-dir e --studio-dir da janela de manutenção")
    return args


def http(args, path, body=None):
    headers = {
        "Content-Type": "application/json",
        "X-API-Key": os.environ.get("M8_API_KEY", ""),
    }
    req = urllib.request.Request(
        args.url.rstrip("/") + path,
        headers=headers,
        data=json.dumps(body).encode() if body is not None else None,
    )
    with urllib.request.urlopen(req, timeout=7200) as resp:
        return json.load(resp)


def create_fixture(args, skill):
    project = "verify-008-" + uuid4().hex[:12]
    http(args, "/v1/projects/" + project + "/init", {})
    folder = args.studio_dir / "projects" / project
    pkg = args.client_dir / "skill-packages" / skill / "1.0.0"
    seed = json.loads(
        (args.client_dir / "skill-packages/library-seed.json").read_text(
            encoding="utf-8"
        )
    )
    doc = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
    spec = {"duration": 1, "skills": [{"ref": skill + "@1.0.0", "inputs": {}}]}
    http(args, "/v1/projects/" + project + "/scene-compile", {"spec": spec})
    example = (pkg / doc["examples"][0]).read_text(encoding="utf-8")
    (folder / "hf/index.html").write_text(example, encoding="utf-8")
    return (
        project,
        folder,
        example,
        next(x["snapshot_sha256"] for x in seed["packages"] if x["id"] == skill),
    )


def render(args, project, name):
    before = time.monotonic()
    result = http(
        args,
        "/v1/projects/" + project + "/render",
        {
            "quality": "draft",
            "output_name": name,
            "run_qa": False,
            "fps": 24,
            "gpu": False,
        },
    )
    return {"elapsed_s": time.monotonic() - before, "result": result}


def emit(args, result):
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    print(text)
