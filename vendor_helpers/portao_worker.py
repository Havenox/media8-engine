"""Serial JSON-lines transport for the existing portão CLI and RapidOCR cache."""

from __future__ import annotations

import atexit
import contextlib
import ctypes
import io
import json
import resource
import sys
import time
from functools import cache
from pathlib import Path

started = time.perf_counter()
import portao


class _NvmlMemory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_uint64), ("free", ctypes.c_uint64), ("used", ctypes.c_uint64)]


@cache
def _gpu_monitor():
    try:
        nvml = ctypes.CDLL("libnvidia-ml.so.1")
        if nvml.nvmlInit_v2() != 0:
            return None
    except (OSError, AttributeError):
        return None
    atexit.register(nvml.nvmlShutdown)
    device = ctypes.c_void_p()
    if nvml.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(device)) != 0:
        return None
    return nvml, device


def _gpu_snapshot():
    monitor = _gpu_monitor()
    if monitor is None:
        return None
    nvml, device = monitor
    data = _NvmlMemory()
    if nvml.nvmlDeviceGetMemoryInfo(device, ctypes.byref(data)) == 0:
        return data.used / (1024 * 1024)
    return None


def _memory():
    try:
        cgroup = int(Path("/sys/fs/cgroup/memory.current").read_text()) / (1024 * 1024)
    except (OSError, ValueError):
        cgroup = None
    try:
        gpu = _gpu_snapshot()
    except (OSError, AttributeError):
        gpu = None
    return {"gpu_global_used_mib": gpu, "cgroup_current_mib": cgroup}


def main() -> None:
    print(json.dumps({"ready": True, "import_sec": time.perf_counter() - started}), flush=True)
    for line in sys.stdin:
        args = json.loads(line)
        if args is None:
            return
        out, err = io.StringIO(), io.StringIO()
        memory_before = _memory()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = portao.main(args, observe=True)
            data = json.loads(out.getvalue().strip().splitlines()[-1]) if code in (0, 1) else None
            if data and "performance" in data:
                data["performance"]["portao"]["memory"] = {
                    "before": memory_before, "after": _memory(),
                    "worker_max_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
                }
            response = {"result": data, "error": err.getvalue()[-1500:] if code == 2 else None}
        except Exception as exc:
            response = {"result": None, "error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
