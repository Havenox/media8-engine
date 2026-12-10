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
MUSICAL = ("beat", "onset", "turn", "energy_peak")


def frame(seconds, fps):
    return int(
        (Decimal(str(seconds)) * Decimal(str(fps))).to_integral_value(
            rounding=ROUND_HALF_UP
        )
    )


def scan_audio(path):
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
    samples = np.frombuffer(result.stdout, dtype="<i2").astype(float) / 32768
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
