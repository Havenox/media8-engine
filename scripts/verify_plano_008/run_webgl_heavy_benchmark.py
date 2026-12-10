import math
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

from maintenance import create_fixture, emit, ephemeral_projects, http, parser, render


def memory(container):
    command = ["docker", "exec", container, "cat", "/sys/fs/cgroup/memory.current"]
    return int(subprocess.check_output(command, text=True).strip()) / (1024**2)


def main():
    args = parser("benchmark")
    if args.dry_run:
        return
    with ephemeral_projects(args):
        run(args)


def run(args):
    project, _, _, snapshot = create_fixture(args, "threejs-scene-motion")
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

    latency = capture_latency(rounds)
    report = {
        "project": project,
        "chromium": chromium,
        "seed_sha256": snapshot,
        "fps": 24,
        "canvas": [320, 180],
        "duration_s": 1,
        "warmup": warmup,
        "rounds": rounds,
        "capture_latency": latency,
        "recommended_extra_ram_mb": math.ceil(
            max(r["peak_ram_mb"] - r["initial_ram_mb"] for r in rounds) * 1.25
        ),
        "recommended_timeout_sec": math.ceil(max(r["elapsed_s"] for r in rounds) * 1.5),
        "margin": "25% RAM, 50% tempo",
        "restored_limit": final["render_hf_effective"],
    }
    emit(args, report)
    if latency["missing_rounds"]:
        raise RuntimeError("Rodadas sem captureAvgMs ou captureMaxMs no payload perf")


def capture_latency(rounds):
    averages, peaks, missing = [], [], []
    aliases = {"capturemaxms", "maxcapturems", "worstcapturems", "capturep100ms"}

    def values(obj, keys):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if (
                    key.lower() in keys
                    and type(value) in (int, float)
                    and math.isfinite(value)
                    and value >= 0
                ):
                    yield value
                yield from values(value, keys)
        elif isinstance(obj, list):
            for item in obj:
                yield from values(item, keys)

    for number, row in enumerate(rounds, 1):
        perf = row["result"]["render"].get("perf")
        avg = max(values(perf, {"captureavgms"}), default=None)
        peak = max(values(perf, aliases), default=None)
        row.update(capture_avg_ms=avg, capture_max_ms=peak)
        if avg is not None:
            averages.append(avg)
        if peak is not None:
            peaks.append(peak)
        if avg is None and peak is None:
            missing.append(number)
    return {
        "worst_observed_average_ms": max(averages, default=None),
        "worst_reported_max_ms": max(peaks, default=None),
        "average_rounds": len(averages),
        "max_rounds": len(peaks),
        "missing_rounds": missing,
        "interpretation": "A pior média é o maior captureAvgMs entre as rodadas. O pico considera apenas rodadas que informaram um máximo.",
    }


if __name__ == "__main__":
    main()
