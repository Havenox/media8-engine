"""Mapa de eventos da mídia alvo e resolução temporal em frames de fim exclusivo."""

import hashlib
import json
import math
import re
import subprocess
from decimal import ROUND_HALF_UP, Decimal

from .editorial_schema import asset
from .ref_profiles import sha

EXTRACTOR = "m8-envelope-1"
VOICE_ENVELOPE_EXTRACTOR = "m8-voice-envelope-1"
MUSICAL = ("beat", "onset", "turn", "energy_peak")


def frame(seconds, fps):
    return int(
        (Decimal(str(seconds)) * Decimal(str(fps))).to_integral_value(
            rounding=ROUND_HALF_UP
        )
    )


def _decode_pcm_mono_8k(path):
    import numpy as np

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "8000",
        "-f",
        "s16le",
        "-",
    ]
    result = subprocess.run(cmd, capture_output=True, check=False)
    if result.returncode:
        raise ValueError(
            "Falha ao decodificar a faixa alvo: "
            + result.stderr.decode(errors="replace")[-240:]
        )
    return np.frombuffer(result.stdout, dtype="<i2").astype(float) / 32768


def scan_audio(path):
    import numpy as np

    samples = _decode_pcm_mono_8k(path)
    step = 80
    windows = len(samples) // step
    groups = samples[: windows * step].reshape(-1, step)
    power = np.sqrt(np.mean(groups**2, axis=1)) if windows else np.array([])
    events = {k: [] for k in MUSICAL}
    if len(power) < 5 or float(power.max()) < 1e-5:
        return events, len(samples) / 8000
    flux = np.maximum(0, np.diff(power, prepend=0))
    floor = max(0.002, np.percentile(flux, 70) * 2, flux.max() * 0.09)
    last = -10
    for i, v in enumerate(flux):
        if v >= floor and i - last >= 7 and v == max(flux[max(0, i - 1) : i + 3]):
            events["onset"].append(i / 100)
            last = i
    onsets = np.array(events["onset"])
    if len(onsets) >= 3:
        gaps = np.diff(onsets)
        valid = gaps[(gaps >= 0.2) & (gaps <= 2)]
        if len(valid):
            period = float(np.median(valid))
            # Só reportar batidas sustentadas por ataques medidos.
            if (
                np.mean(np.abs(valid / period - np.round(valid / period)) < 0.16)
                >= 0.68
            ):
                anchor = onsets[0]
                events["beat"] = [
                    float(t)
                    for t in onsets
                    if abs((t - anchor) / period - round((t - anchor) / period)) < 0.16
                ]
    for start in range(0, windows, 50):
        block = power[start : start + 50]
        peak = start + int(np.argmax(block))
        if power[peak] >= np.percentile(power, 80) and power[peak] > 0.01:
            events["energy_peak"].append(peak / 100)
        if start >= 100 and block.mean() > max(
            0.01, 2 * power[start - 100 : start].mean()
        ):
            events["turn"].append(start / 100)
    return events, len(samples) / 8000


def build(project, spec, words, source_kind, duration, fps, revision):
    media = spec.get("event_source")
    path = asset(project, media) if media else project / "hf/assets/cut.mp4"
    if media and not path.is_file():
        raise ValueError("event_source ausente")
    media_hash = sha(path) if path.is_file() else None
    word_hash = hashlib.sha256(
        json.dumps(words, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    raw = spec.get("target_events")
    cached = project / "recipe/events.json"
    musical = {k: [] for k in MUSICAL}
    media_duration = duration
    provenance = "unavailable"
    if raw is not None:
        if not media_hash or raw.get("source_sha256") != media_hash:
            raise ValueError("target_events não corresponde ao SHA-256 da mídia alvo")
        if not isinstance(raw.get("events"), dict) or raw["events"].keys() - set(
            MUSICAL
        ):
            raise ValueError("Eventos musicais desconhecidos")
        musical.update(raw["events"])
        provenance = "target-analysis"
        media_duration = float(raw.get("duration", duration))
    elif path.is_file() and (
        media
        or any(
            isinstance(v.get("at"), str)
            and not v["at"].startswith("word:")
            or isinstance(v.get("duration"), str)
            for v in spec.get("motion_instances", [])
        )
    ):
        old = json.loads(cached.read_text(encoding="utf-8")) if cached.is_file() else {}
        if old.get("source_sha256") == media_hash and old.get("extractor") == EXTRACTOR:
            musical = {
                k: [v["start_s"] for v in old["events"] if v["type"] == k]
                for k in MUSICAL
            }
            media_duration = old["media_duration_s"]
        else:
            musical, media_duration = scan_audio(path)
        provenance = EXTRACTOR
    entries = []
    for i, w in enumerate(words, 1):
        entries.append(
            {
                "type": "word",
                "index": i,
                "value": w["text"],
                "start_s": w["start"],
                "end_s": w["end"],
                "source": source_kind,
                "confidence": w.get("score"),
            }
        )
    for kind, values in musical.items():
        if (
            not isinstance(values, list)
            or any(
                type(t) not in (int, float)
                or not math.isfinite(t)
                or not 0 <= t <= media_duration
                for t in values
            )
            or values != sorted(set(values))
        ):
            raise ValueError("Eventos inválidos: " + kind)
        for i, t in enumerate(values, 1):
            entries.append(
                {
                    "type": kind,
                    "index": i,
                    "start_s": t,
                    "end_s": t,
                    "source": provenance,
                    "confidence": None,
                }
            )
    return {
        "schema_version": 1,
        "revision": revision,
        "time_base": "seconds",
        "fps": fps,
        "source": media or ("hf/assets/cut.mp4" if media_hash else None),
        "source_sha256": media_hash,
        "words_sha256": word_hash,
        "extractor": provenance,
        "media_duration_s": media_duration,
        "coverage": {k: len(v) for k, v in musical.items()},
        "events": entries,
        "bindings": [],
    }


def select(bound, events, occurrence=None):
    if type(bound) in (float, int) and math.isfinite(bound):
        return float(bound), None
    if not isinstance(bound, str) or ":" not in bound:
        raise ValueError("Expressão de evento inválida")
    kind, name = bound.split(":", 1)
    if kind == "word":
        if "#" in name:
            name, number = name.rsplit("#", 1)
            if not number.isdigit():
                raise ValueError("Ocorrência inválida")
            occurrence = int(number)
        candidates = [
            e
            for e in events
            if e["type"] == "word"
            and e["value"].strip(".,!?:").casefold() == name.casefold()
        ]
        if len(candidates) > 1 and occurrence is None:
            raise ValueError("Palavra ambígua: " + bound)
        i = 1 if occurrence is None else occurrence
    else:
        if kind not in MUSICAL or not name.isdigit():
            raise ValueError("Evento inválido: " + bound)
        i = int(name)
        candidates = [e for e in events if e["type"] == kind]
    if type(i) is not int or not 1 <= i <= len(candidates):
        raise ValueError("Evento ausente: " + bound)
    return candidates[i - 1]["start_s"], candidates[i - 1]


def bind(instance, timeline, duration):
    start, event = select(
        instance["at"], timeline["events"], instance.get("occurrence")
    )
    length = instance["duration"]
    if isinstance(length, str) and re.fullmatch(r"[1-9]\d*_beats", length):
        beats = [e["start_s"] for e in timeline["events"] if e["type"] == "beat"]
        index = next((i for i, t in enumerate(beats) if t >= start - 1e-8), len(beats))
        last = index + int(length.split("_")[0])
        if last >= len(beats):
            raise ValueError("Batidas insuficientes para " + length)
        end = start + beats[last] - beats[index]
    elif type(length) in (int, float) and math.isfinite(length):
        end = start + float(length)
    else:
        raise ValueError("Duração inválida")
    limit = (
        min(duration, timeline["media_duration_s"])
        if event or isinstance(length, str)
        else duration
    )
    fps = timeline["fps"]
    a, b = frame(start, fps), frame(end, fps)
    if not 0 <= start < end <= limit + 1e-8 or b <= a:
        raise ValueError("Instância fora da mídia ou com duração inferior a um frame")
    timeline["bindings"].append(
        {
            "instance": instance["id"],
            "at": instance["at"],
            "duration": length,
            "event": event,
            "start_frame": a,
            "end_frame": b,
        }
    )
    return a, b


def _compute_speech_spans(rms: list[float], fps: float, *, threshold: float = 0.08, merge_gap_s: float = 0.18) -> list[list[float]]:
    raw: list[list[float]] = []
    start_idx: int | None = None
    for idx, val in enumerate(rms):
        if val >= threshold and start_idx is None:
            start_idx = idx
        elif val < threshold and start_idx is not None:
            raw.append([round(start_idx / fps, 3), round(idx / fps, 3)])
            start_idx = None
    if start_idx is not None:
        raw.append([round(start_idx / fps, 3), round(len(rms) / fps, 3)])
    merged: list[list[float]] = []
    for span in raw:
        if merged and span[0] - merged[-1][1] <= merge_gap_s:
            merged[-1][1] = span[1]
        else:
            merged.append(span)
    return merged


def extract_voice_envelope(
    project,
    spec: dict,
    duration: float,
    fps: float,
    *,
    enabled: bool = True,
    force_refresh: bool = False,
):
    """Extrai curva determinística de amplitude vocal por frame para lip-sync 2.5D e 3D."""
    if not enabled:
        raise ValueError("Extração de voice_envelope desabilitada (VOICE_ENVELOPE_ENABLED=false)")
    import numpy as np
    from .edit_presets import write

    fps_val = float(fps)
    if fps_val <= 0:
        raise ValueError("fps inválido para voice_envelope")
    explicit_src = spec.get("narration_source")
    if explicit_src:
        source_path = asset(project, explicit_src)
        if not source_path.is_file():
            raise ValueError("narration_source ausente: " + str(explicit_src))
        source_rel = str(explicit_src)
    else:
        source_path = project / "hf/assets/cut.mp4"
        source_rel = "hf/assets/cut.mp4" if source_path.is_file() else None

    cache_path = project / "recipe/voice-envelope.json"
    source_hash = sha(source_path) if source_path.is_file() else None
    if (
        not force_refresh
        and source_hash is not None
        and cache_path.is_file()
    ):
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cached = {}
        if (
            cached.get("extractor") == VOICE_ENVELOPE_EXTRACTOR
            and cached.get("source_sha256") == source_hash
            and float(cached.get("fps") or 0) == fps_val
            and cached.get("frame_count", 0) >= 1
        ):
            return cached

    if source_path.is_file():
        samples = _decode_pcm_mono_8k(source_path)
        audio_dur = len(samples) / 8000.0
        eff_dur = max(float(duration or 0.0), audio_dur)
        total_frames = max(1, math.ceil(eff_dur * fps_val - 1e-7))
        raw_rms: list[float] = []
        for idx in range(total_frames):
            i0 = int(math.floor(idx * 8000.0 / fps_val))
            i1 = int(math.floor((idx + 1) * 8000.0 / fps_val))
            if i0 >= len(samples):
                raw_rms.append(0.0)
                continue
            chunk = samples[i0 : max(i0 + 1, i1)]
            raw_rms.append(float(np.sqrt(np.mean(chunk**2))))
        peak_raw = float(np.max(np.abs(samples))) if len(samples) else 0.0
        peak_dbfs = round(20.0 * math.log10(max(peak_raw, 1e-6)), 2)
        arr = np.array(raw_rms, dtype=float)
        ref = max(1e-4, float(np.percentile(arr, 98)) if len(arr) else 1e-4)
        rms = [round(min(1.0, max(0.0, float(v / ref))), 3) for v in arr]
        provenance = VOICE_ENVELOPE_EXTRACTOR
    else:
        eff_dur = max(0.1, float(duration or 0.1))
        total_frames = max(1, math.ceil(eff_dur * fps_val - 1e-7))
        rms = [0.0] * total_frames
        peak_dbfs = -120.0
        provenance = "synthetic_silence"

    payload = {
        "schema_version": 1,
        "extractor": provenance,
        "fps": fps_val,
        "duration_s": round(eff_dur, 3),
        "frame_count": len(rms),
        "source": source_rel,
        "source_sha256": source_hash,
        "peak_dbfs": peak_dbfs,
        "speech_spans": _compute_speech_spans(rms, fps_val),
        "rms": rms,
    }
    write(cache_path, payload)
    return payload
