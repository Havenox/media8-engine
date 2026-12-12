"""Publica um ref-profile por série e reutiliza os breakdowns de cada episódio."""

from __future__ import annotations

import asyncio
import json
import math
import tempfile
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, median
from typing import Any, Literal

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field, HttpUrl, model_validator

from . import clients, ref_profiles as refs, transfer, url_ingest
from .edit_presets import read, write
from .editorial_schema import asset
from .job_queue import EpisodeCancelled, current_episode, current_job


class Episode(BaseModel):
    episode_id: str = Field(min_length=1, max_length=96, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    project_id: str | None = None
    rel_path: str | None = None
    server_path: str | None = None
    url: HttpUrl | None = None
    sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    transcript: str | dict[str, Any] | list[Any] | None = None
    transcript_rel_path: str | None = None

    @model_validator(mode="after")
    def validate_source(self):
        if bool(self.project_id) != bool(self.rel_path):
            raise ValueError("Informe project_id e rel_path em conjunto")
        sources = sum(bool(source) for source in (self.project_id, self.server_path, self.url))
        if sources > 1 or (sources == 0 and not self.sha256):
            raise ValueError("Informe uma origem ou o SHA-256 de evidência existente")
        if self.transcript_rel_path and (not self.project_id or self.transcript is not None):
            raise ValueError("O caminho da transcrição exige projeto e substitui transcript")
        return self


class SeriesRequest(BaseModel):
    series_id: str = Field(min_length=1, max_length=96, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    episodes: list[Episode] = Field(default_factory=list, max_length=2000)
    coverage: Literal["all", "sample"] = "all"
    selected_episode_ids: list[str] = Field(default_factory=list)
    allow_partial_publish: bool = False
    publish_partial: bool = False
    resume: bool = False
    cached_only: bool = False
    lang: Literal["en", "zh"] = "en"
    ocr: bool = True
    stems: bool = True
    packaging: bool = True
    batch_id: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_coverage(self):
        ids = [episode.episode_id for episode in self.episodes]
        selected = set(self.selected_episode_ids)
        if len(ids) != len(set(ids)) or len(selected) != len(self.selected_episode_ids):
            raise ValueError("O manifesto ou a amostra contém episódios repetidos")
        if not ids and not self.resume:
            raise ValueError("Informe a lista ordenada de episódios")
        if self.coverage == "sample" and ids and (not selected or selected - set(ids)):
            raise ValueError("Informe uma amostra de episódios do manifesto")
        if self.coverage == "all" and selected:
            raise ValueError("Use selected_episode_ids apenas com coverage=sample")
        if self.cached_only and not (self.publish_partial and self.resume):
            raise ValueError("Publicar só evidências existentes exige resume e publish_partial")
        return self


def profile_id(series_id: str) -> str:
    return "ref-" + refs.digest("series:" + series_id)[:32]


def enqueue(cfg, scheduler, queue, req: SeriesRequest) -> dict:
    root = refs.library_root(cfg)
    identifier = profile_id(req.series_id)
    manifest = root / identifier / "series-request.json"
    if not req.episodes:
        if not manifest.is_file():
            raise HTTPException(404, "Manifesto anterior da série não encontrado")
        previous = read(manifest)
        previous.update(
            resume=True, batch_id=req.batch_id, publish_partial=req.publish_partial,
            allow_partial_publish=req.allow_partial_publish, cached_only=req.publish_partial,
        )
        req = SeriesRequest.model_validate(previous)
    batch_id = req.batch_id or f"rea-series-{req.series_id}-{uuid.uuid4().hex[:8]}"
    ticket = queue.submit_async(
        lambda: analyze(cfg, scheduler, req), project_id=None, operation="rea_series",
        batch_id=batch_id, requires_resource=True,
    )
    selected_ids = set(req.selected_episode_ids) if req.coverage == "sample" else {item.episode_id for item in req.episodes}
    queue.init_episodes(ticket["job_id"], [
        (item.episode_id, item.episode_id in selected_ids) for item in req.episodes
    ])
    selected = len(selected_ids)
    return {
        **ticket, "series_job_id": ticket["job_id"], "profile_id": identifier,
        "analyzed": 0, "total": len(req.episodes), "selected": selected,
        "rea_coverage": f"0/{len(req.episodes)}",
    }


@asynccontextmanager
async def episode_source(cfg, item: Episode):
    if item.url:
        url = str(item.url)
        publication = refs.publication(await clients.inspect_url_via_downloader(cfg, url=url), url)
        cfg.ingest_tmp_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="rea-series-", dir=cfg.ingest_tmp_dir) as directory:
            path = Path(directory) / "reference.mp4"
            stack, remote = await clients.open_downloader_stream(
                cfg, url=url, max_height=1080, normalize_h264=False,
            )
            try:
                metadata = url_ingest._media_headers_dict(remote.headers)
                await url_ingest._stream_to_temp_file(remote, path, metadata["sha256"])
            finally:
                await stack.aclose()
            yield path, {"multipart": True, "pub": publication, "variant": metadata}
        return
    if item.project_id or item.server_path:
        path = transfer.resolve_rea_target(
            cfg, server_path=item.server_path, project_id=item.project_id, rel_path=item.rel_path,
        )
        yield path, {"multipart": False}
        return
    raise FileNotFoundError("Sem evidência REA compatível para este SHA-256")


async def _episode(cfg, scheduler, client, item: Episode, wanted):
    root = refs.library_root(cfg)
    if item.sha256 and not (item.project_id or item.server_path or item.url):
        cached = await asyncio.to_thread(refs.find_episode, root, item.sha256, wanted)
        if cached:
            return cached
    headers = {"X-API-Key": cfg.rea_video_api_key}
    async with episode_source(cfg, item) as (path, options):
        return await refs.collect(cfg, scheduler, client, headers, path, wanted, **options,
                                  expected_sha=item.sha256, internal=True)


def _transcript(cfg, root, episode: Episode) -> dict | None:
    value = episode.transcript
    if episode.transcript_rel_path:
        path = transfer.resolve_rea_target(cfg, project_id=episode.project_id, rel_path=episode.transcript_rel_path)
        value = read(path) if path.suffix.lower() == ".json" else path.read_text(encoding="utf-8-sig")
    if value is None:
        return None
    fingerprint = refs.digest(json.dumps(value, ensure_ascii=False, sort_keys=True))
    path = root / ".episode-evidence" / "transcripts" / (fingerprint + ".json")
    if not path.is_file():
        write(path, value)
    return {"path": path.relative_to(root).as_posix(), "sha256": refs.sha(path)}


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _stats(values):
    if not values:
        return None
    return {
        "count": len(values), "mean": round(mean(values), 4), "median": round(median(values), 4),
        "min": min(values), "max": max(values),
    }


def _episode_metrics(index, entry, breakdown):
    shots = breakdown["shots"]
    audio = breakdown.get("audio") or {}
    packaging = breakdown.get("packaging") or {}
    music = audio.get("music") or {}
    duration = _number((breakdown.get("source") or {}).get("duration"))
    lengths = []
    for shot in shots:
        length = _number(shot.get("duration"))
        start, end = _number(shot.get("start")), _number(shot.get("end"))
        if length is None and start is not None and end is not None:
            length = end - start
        if length is not None and length >= 0:
            lengths.append(length)
    if duration is None and shots:
        duration = _number(shots[-1].get("end"))
    cuts = max(0, len(shots) - 1)
    stats = {
        "duration_sec": duration, "cut_count": cuts,
        "cuts_per_minute": round(60 * cuts / duration, 4) if duration and duration > 0 else None,
        "shot_duration_sec": _stats(lengths), "music_bpm": _number(music.get("bpm")),
        "cuts_on_beat_ratio": _number(audio.get("cuts_on_beat_ratio")),
        "beat_synced_edit": audio.get("beat_synced_edit"), "has_audio": audio.get("has_audio"),
    }
    findings = []

    def evidence(kind, timestamp, pointer, method, quality=None, label=None):
        if _number(timestamp) is not None:
            findings.append((kind, {
                "episode_index": index, "episode_id": entry["episode_id"], "timestamp_sec": timestamp,
                "artifact_ref": f"episodes/{entry['episode_id']}/breakdown.json#{pointer}",
                "detection_method": method, "confidence": quality, "label": label,
            }))

    for ordinal, shot in enumerate(shots[1:], start=1):
        evidence("cut", shot.get("start"), f"/shots/{ordinal}/start", "rea.shot_detection")
    for ordinal, cue in enumerate(packaging.get("text_cues") or []):
        quality = next((cue[key] for key in ("confidence", "score", "conf") if cue.get(key) is not None), "unverified")
        evidence("text_overlay", cue.get("start", cue.get("t0")), f"/packaging/text_cues/{ordinal}",
                 "rea.packaging_ocr", quality, cue.get("kind"))
    for ordinal, event in enumerate((audio.get("sfx") or {}).get("events") or []):
        evidence("sound_effect", event.get("t", event.get("start")), f"/audio/sfx/events/{ordinal}",
                 event.get("source") or "rea.audio_sfx", event.get("confidence", "unverified"), event.get("type"))
    return stats, findings


async def analyze(cfg, scheduler, req: SeriesRequest):
    root = refs.library_root(cfg)
    identifier = profile_id(req.series_id)
    parent = root / identifier
    parent.mkdir(parents=True, exist_ok=True)
    wanted = refs.options(cfg, req.lang, req.ocr, req.stems, req.packaging)
    job = current_job.get()
    async with refs.flight(root, "series:" + identifier), httpx.AsyncClient(timeout=900) as client:
        write(parent / "series-request.json", req.model_dump(mode="json", exclude={"batch_id", "cached_only"}))
        progress_path = parent / "episode-progress.json"
        saved = read(progress_path) if progress_path.is_file() else {}
        staged_mode = cfg.rea_series_staged and not req.cached_only
        source_keys = {
            item.episode_id: refs.digest(json.dumps(
                item.model_dump(mode="json", exclude={"transcript", "transcript_rel_path"}), sort_keys=True,
            ))
            for item in req.episodes
        }
        staged_evidence = set()

        def remember_episode(episode_id, fingerprint):
            key = source_keys[episode_id]
            if saved.get(key) != fingerprint:
                saved[key] = fingerprint
                write(progress_path, saved)
            if job is not None and staged_mode and episode_id not in staged_evidence:
                staged_evidence.add(episode_id)
                job.record_progress({
                    "analyzed": len(staged_evidence), "total": total, "selected": len(selected),
                    "rea_coverage": f"{len(staged_evidence)}/{total}", "last_episode_id": episode_id,
                })

        entries = []
        pattern_evidence = defaultdict(list)
        total = len(req.episodes)
        selected = set(req.selected_episode_ids) if req.coverage == "sample" else {
            episode.episode_id for episode in req.episodes
        }
        staged = {}
        if staged_mode:
            from .rea_waves import collect_series

            staged = await collect_series(
                cfg, scheduler, client, parent, [item for item in req.episodes if item.episode_id in selected], wanted,
                remember_episode=remember_episode,
            )
        analyzed = 0
        for index, item in enumerate(req.episodes, start=1):
            if job is not None:
                job.checkpoint()
            entry = {"episode_index": index, "episode_id": item.episode_id, "status": "not_selected"}
            episode_context = current_episode.set(item.episode_id)
            try:
                if job is not None:
                    job.checkpoint()
                    if item.episode_id in selected and item.episode_id not in staged:
                        job.record_episode(status="running", stage="preparing")
                entry["transcript"] = await asyncio.to_thread(_transcript, cfg, root, item)
                if item.episode_id in selected:
                    if req.cached_only:
                        fingerprint = item.sha256 or saved.get(source_keys[item.episode_id])
                        match = fingerprint and await asyncio.to_thread(refs.find_episode, root, fingerprint, wanted)
                        if not match:
                            raise FileNotFoundError("Episódio ainda sem evidência REA compatível")
                        directory, doc = match
                    elif item.episode_id in staged:
                        result = staged[item.episode_id]
                        if isinstance(result, BaseException):
                            raise result
                        directory, doc = result
                    else:
                        directory, doc = await _episode(cfg, scheduler, client, item, wanted)
                    entry.update(
                        status="analyzed", media_sha256=doc["variant"]["sha256"],
                        breakdown_sha256=doc["breakdown_sha256"], options=doc["options"],
                        evidence_path=directory.relative_to(root).as_posix(),
                    )
                    breakdown = await asyncio.to_thread(read, directory / "breakdown.json")
                    if job is not None:
                        job.checkpoint()
                    entry["metrics"], findings = _episode_metrics(index, entry, breakdown)
                    for kind, evidence in findings:
                        pattern_evidence[kind].append(evidence)
                    remember_episode(item.episode_id, entry["media_sha256"])
                    analyzed += 1
                    if job is not None:
                        job.record_episode(status="completed", stage="completed", evidence_path=entry["evidence_path"])
            except EpisodeCancelled:
                entry = {"episode_index": index, "episode_id": item.episode_id, "status": "cancelled"}
                job.record_episode(status="cancelled", stage="cancelled")
            except (httpx.HTTPError, ValueError, OSError, RuntimeError, HTTPException) as exc:
                entry.update(status="failed", error=str(exc))
                if job is not None:
                    job.record_episode(status="failed", stage="failed", error=str(exc))
            finally:
                current_episode.reset(episode_context)
            entries.append(entry)
            if job is not None and (not staged_mode or index == total):
                job.record_progress({
                    "analyzed": analyzed, "total": total, "selected": len(selected),
                    "failed": sum(item["status"] == "failed" for item in entries),
                    "cancelled": sum(item["status"] == "cancelled" for item in entries), "rea_coverage": f"{analyzed}/{total}",
                    "last_episode_id": item.episode_id,
                })
        if job is not None:
            job.checkpoint()
        if analyzed == 0 or (analyzed < len(selected) and not (req.allow_partial_publish or req.publish_partial)):
            raise HTTPException(409, f"Cobertura REA {analyzed}/{total}. Evidências preservadas para retomada.")

        available = [entry for entry in entries if entry["status"] == "analyzed"]
        available_ids = {entry["episode_id"] for entry in available}
        stats = {}
        for key in ("cuts_per_minute", "music_bpm", "cuts_on_beat_ratio"):
            stats[key] = _stats([value for e in available if (value := e["metrics"][key]) is not None])
        for key in ("mean", "median"):
            stats[f"{key}_shot_duration_sec"] = _stats([
                e["metrics"]["shot_duration_sec"][key] for e in available if e["metrics"]["shot_duration_sec"] is not None
            ])
        patterns = {}
        for kind, findings in sorted(pattern_evidence.items()):
            with_signal = {row["episode_id"] for row in findings}
            patterns[kind] = {
                "episodes_detected": len(with_signal), "episodes_analyzed": analyzed, "event_count": len(findings),
                "episodes_without_detection": sorted(available_ids - with_signal), "evidence": findings,
            }
        coverage_status = "complete" if analyzed == total else "sample" if analyzed == len(selected) else "partial"
        consolidated = {
            "series_id": req.series_id, "name": req.name or req.series_id, "scope": "series",
            "coverage_status": coverage_status, "rea_coverage": f"{analyzed}/{total}", "coverage_mode": req.coverage,
            "analyzed": analyzed, "total": total, "selected": len(selected), "episodes": entries,
            "episode_distributions": stats, "patterns": patterns, "options": wanted,
        }
        revisions = [doc["revision"] for doc in refs.catalog(root) if doc["id"] == identifier]
        if revisions:
            last = parent / f"r{max(revisions)}"
            previous = read(last / "profile.json")
            if read(last / "breakdown.json") == consolidated:
                if job is not None:
                    job.committed = True
                return refs.response(root, previous)
        revision = max(revisions, default=0) + 1
        with tempfile.TemporaryDirectory(prefix=".series-staging-", dir=parent) as scratch:
            stage = Path(scratch) / "revision"
            stage.mkdir()
            write(stage / "breakdown.json", consolidated)
            write(stage / "files.json", {})
            index = {
                "coverage_status": coverage_status, "rea_coverage": consolidated["rea_coverage"],
                "episode_distributions": stats,
                "detected_signals": {
                    key: {field: value for field, value in pattern.items() if field != "evidence"}
                    for key, pattern in patterns.items()
                },
            }
            doc = {
                "schema_version": 1, "type": "ref-profile", "scope": "series", "series_id": req.series_id,
                "id": identifier, "revision": revision, "version": "1.0.0", "name": consolidated["name"],
                "status": "ready", "created_at": datetime.now(UTC).isoformat(), "options": wanted,
                "breakdown": "breakdown.json", "breakdown_sha256": refs.sha(stage / "breakdown.json"),
                "artifact_manifest": "files.json", "artifact_manifest_sha256": refs.sha(stage / "files.json"),
                "coverage_status": coverage_status, "rea_coverage": consolidated["rea_coverage"],
                "agent_index": index,
            }
            write(stage / "profile.json", doc)
            write(stage / "response.json", {
                "scope": "series", "series_id": req.series_id, "coverage_status": coverage_status,
                "rea_coverage": consolidated["rea_coverage"], "analyzed": analyzed, "total": total,
            })
            if job is not None:
                job.checkpoint()
            stage.rename(parent / f"r{revision}")
            if job is not None:
                job.committed = True
        return refs.response(root, doc)


def episode_file(root, directory, episode_id: str, rel_path: str) -> Path:
    breakdown = read(directory / "breakdown.json")
    episode = next((episode for episode in breakdown.get("episodes", []) if episode["episode_id"] == episode_id), None)
    if episode is None:
        raise FileNotFoundError(episode_id)
    if rel_path == "transcript.json" and episode.get("transcript"):
        return asset(root, episode["transcript"]["path"])
    if episode["status"] != "analyzed":
        raise FileNotFoundError(episode_id)
    evidence_dir = asset(root, episode["evidence_path"])
    if rel_path == "breakdown.json":
        return evidence_dir / "breakdown.json"
    manifest = read(evidence_dir / "files.json")
    return asset(evidence_dir, manifest[rel_path]["path"])
