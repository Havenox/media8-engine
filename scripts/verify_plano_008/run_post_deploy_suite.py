"""Verificação consolidada para a janela de manutenção do Plano 008."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from maintenance import http, validate_report_path


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--url", default="http://127.0.0.1:8780")
    p.add_argument("--studio-dir", type=Path)
    p.add_argument("--client-dir", type=Path)
    p.add_argument("--reports-dir", type=Path)
    args = p.parse_args()
    scripts = ["run_seed_and_liquid_glass.py", "run_webgl_heavy_benchmark.py"]
    if args.dry_run:
        print(
            json.dumps(
                {
                    "mode": "dry-run",
                    "calls": 0,
                    "steps": [
                        "health",
                        "edit-presets",
                        "docker pytest -v",
                        *scripts,
                        "scheduler",
                        "skills",
                    ],
                }
            )
        )
        return
    if not (args.studio_dir and args.client_dir and args.reports_dir):
        p.error("Informe --studio-dir, --client-dir e --reports-dir")
    validate_report_path(args.studio_dir, args.reports_dir)
    assert http(args, "/health")["status"] == "ok"
    presets = http(args, "/v1/library/edit-presets")
    assert any(
        d["id"] == "media8-preset-v1" and d["type"] == "edit-preset"
        for d in presets["edit_presets"]
    )
    # Sobrescrever os caminhos antes de importar a app, inclusive quando pytest falhar.
    isolated_pytest = """set -eu
sandbox=$(mktemp -d /tmp/_m8_plano008_XXXXXX)
trap 'rm -rf -- "$sandbox"' EXIT
export M8_STUDIO_DATA="$sandbox/studio" JOBS_DIR="$sandbox/jobs" STATE_DIR="$sandbox/state"
export INGEST_TMP_DIR="$sandbox/ingest" STORAGE_BACKEND=local-ssd
pytest -v -p no:cacheprovider --basetemp "$sandbox/pytest"
"""
    subprocess.run(
        ["docker", "exec", "media8-engine", "sh", "-c", isolated_pytest], check=True
    )
    args.reports_dir.mkdir(parents=True, exist_ok=True)
    for script in scripts:
        subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name(script)),
                "--url",
                args.url,
                "--studio-dir",
                str(args.studio_dir),
                "--client-dir",
                str(args.client_dir),
                "--report",
                str(args.reports_dir / (Path(script).stem + ".json")),
            ],
            check=True,
        )
    state = http(args, "/v1/scheduler")
    assert state["render_hf_effective"] == state["pool_limits"]["render_hf"]
    assert len(http(args, "/v1/library/skills")["skills"]) >= 8


if __name__ == "__main__":
    main()
