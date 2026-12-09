import json
import math
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from maintenance import parser, http, create_fixture, render, emit


def memory(container):
    command = ["docker", "exec", container, "cat", "/sys/fs/cgroup/memory.current"]
    return int(subprocess.check_output(command, text=True).strip()) / (1024**2)


def main():
    args = parser("benchmark")
    if args.dry_run:
        return
    project, folder, _, snapshot = create_fixture(args, "threejs-scene-motion")
    light, _, _, _ = create_fixture(args, "apple-liquid-glass")
    initial = http(args, "/v1/scheduler")
    if initial["active"]:
        raise RuntimeError("Execute a calibração numa janela ociosa")
    chromium = subprocess.check_output(
        [
            "docker",
            "exec",
            args.renderer_container,
            "sh",
            "-c",
            "chromium --version || google-chrome --version",
        ],
        text=True,
    ).strip()
    warmup = render(args, project, "warmup.mp4")
    rounds = []
    with ThreadPoolExecutor(2) as pool:
        for i in range(3):
            start = peak = memory(args.renderer_container)
            future = pool.submit(render, args, project, f"run-{i}.mp4")
            while not future.done():
                peak = max(peak, memory(args.renderer_container))
                time.sleep(0.1)
            rounds.append(
                {**future.result(), "initial_ram_mb": start, "peak_ram_mb": peak}
            )
        heavy = pool.submit(render, args, project, "exclusive.mp4")
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            state = http(args, "/v1/scheduler")
            if any(l["render_profile"] == "webgl-heavy" for l in state["active"]):
                break
            if heavy.done():
                raise RuntimeError("Não observada a admissão exclusiva")
            time.sleep(0.05)
        else:
            raise TimeoutError("Espera pela admissão exclusiva")
        queued = pool.submit(render, args, light, "light.mp4")
        while not heavy.done():
            active = [
                l
                for l in http(args, "/v1/scheduler")["active"]
                if l["pool"] == "render_hf"
            ]
            if (
                any(l["render_profile"] == "webgl-heavy" for l in active)
                and len(active) != 1
            ):
                raise RuntimeError("Concorrência indevida")
            time.sleep(0.1)
        heavy.result()
        queued.result()
    final = http(args, "/v1/scheduler")
    if final["render_hf_effective"] != initial["pool_limits"]["render_hf"]:
        raise RuntimeError("Teto não restaurado")

    def worst_capture(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if key.lower() in {
                    "capturemaxms",
                    "maxcapturems",
                    "worstcapturems",
                    "capturep100ms",
                } and isinstance(value, (int, float)):
                    yield value
                yield from worst_capture(value)
        elif isinstance(obj, list):
            for item in obj:
                yield from worst_capture(item)

    for r in rounds:
        r["worst_capture_ms"] = max(worst_capture(r["result"]), default=None)
    report = {
        "project": project,
        "chromium": chromium,
        "seed_sha256": snapshot,
        "fps": 24,
        "canvas": [320, 180],
        "duration_s": 1,
        "warmup": warmup,
        "rounds": rounds,
        "recommended_extra_ram_mb": math.ceil(
            max(r["peak_ram_mb"] - r["initial_ram_mb"] for r in rounds) * 1.25
        ),
        "recommended_timeout_sec": math.ceil(max(r["elapsed_s"] for r in rounds) * 1.5),
        "margin": "25% RAM, 50% tempo",
        "restored_limit": final["render_hf_effective"],
    }
    emit(args, report)
    if any(r["worst_capture_ms"] is None for r in rounds):
        raise RuntimeError(
            "O renderer deve expor a pior latência de captura no relatório perf para concluir a calibração"
        )


if __name__ == "__main__":
    main()
