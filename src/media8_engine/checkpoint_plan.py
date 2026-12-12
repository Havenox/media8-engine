"""Plan bounded, deterministic frame windows for Visual QA."""

from __future__ import annotations

import math
import re


_NONDETERMINISTIC = re.compile(
    r"\b(?:requestAnimationFrame|setInterval|setTimeout|(?:Date|performance)\.now|Math\.random|THREE\.Clock)\s*\("
)
_WEBGL = re.compile(r"(?:WebGLRenderer|threejs-scene-motion|ShaderMaterial|WebGPU)", re.I)
_MOTION = re.compile(r"(?:\bgsap\b|motion.blur|<video\b|transition:|animation:)", re.I)
_SUBFRAME_BLUR = re.compile(r"(?:data-(?:hf-)?motion-blur|\b(?:registerMotionBlur|motionBlur|samplesPerFrame)\b)", re.I)


def compile_metadata(spec, events, duration, markers, *, render_profile, html, locked=False):
    fps = events["fps"]
    total = math.ceil(duration * fps - 1e-7)
    scenes = sorted(spec.get("scenes", []), key=lambda item: item["start"])
    instances = spec.get("motion_instances", [])
    # The assembled source also includes inline scripts and preserved compositions.
    sources = [html, *(str(scene.get("html", "")) for scene in scenes)]
    unsafe = any(_NONDETERMINISTIC.search(source) for source in sources) or locked
    motion_blur = any(_SUBFRAME_BLUR.search(source) for source in sources)
    checkpoints = []
    for label, seconds in sorted(markers.items(), key=lambda item: item[1]):
        frame = min(total - 1, max(0, math.floor(seconds * fps + 0.5)))
        active = [scene for scene in scenes if scene["start"] <= frame / fps < scene["end"]]
        current = max(active, key=lambda scene: scene["start"], default=None)
        scene_start = math.ceil(current["start"] * fps - 1e-7) if current else 0
        contents = "\n".join(str(scene.get("html", "")) for scene in active)
        if render_profile == "webgl-heavy" or _WEBGL.search(contents):
            complexity, preroll, reason = "complex", 2.0, "threejs_or_webgl"
        elif active or instances or events.get("bindings") or _MOTION.search(html):
            complexity, preroll, reason = "medium", 1.0, "video_or_editorial_motion"
        else:
            complexity, preroll, reason = "simple", 0.0, "static_dom"
        # An overlapping scene can carry animation across the current boundary.
        boundary = min(math.ceil(scene["start"] * fps - 1e-7) for scene in active) if len(active) > 1 else scene_start
        first = max(boundary, frame - math.ceil(preroll * fps))
        checkpoints.append({"label": label, "frame": frame, "seconds": seconds, "start_frame": first,
                            "scene_start_frame": scene_start, "complexity": complexity, "reason": reason})
    windows = []
    for checkpoint in sorted(checkpoints, key=lambda item: (item["start_frame"], item["frame"])):
        first, end = checkpoint["start_frame"], checkpoint["frame"] + 1
        if windows and first <= windows[-1]["end_frame"] + int(fps * 0.1):
            windows[-1]["end_frame"] = max(windows[-1]["end_frame"], end)
        else:
            windows.append({"start_frame": first, "end_frame": end})
    ineligible = "unverified_timeline_state" if unsafe else "unverified_subframe_motion_blur" if motion_blur else None
    return {"version": 1, "fps": fps, "total_frames": total, "checkpoints": checkpoints, "windows": windows,
            "ineligible_reason": ineligible}
