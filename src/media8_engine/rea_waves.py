"""Coordinate short REA windows, durable audio checkpoints and bounded video work."""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import HTTPException

from . import ref_profiles as refs
from .edit_presets import read, write
from .job_queue import EpisodeCancelled, current_episode, current_job
from .rea_remote import exclusive, track

_ITEM_ERRORS = (EpisodeCancelled, httpx.HTTPError, OSError, RuntimeError, ValueError, HTTPException)


@dataclass
class _Work:
    episode_id: str
    path: Path
    source: dict
    sha256: str
    audio_marker: Path | None = None
    audio_job_id: str | None = None
    next_audio_path: Path | None = None


async def _run_window(scheduler, client, base, headers, operation, items, limit, process):
    queue = iter(items)
    next_item = next(queue, None)
    result = {}
    job = current_job.get()

    async def one(item, lease):
        token = current_episode.set(item.episode_id)
        try:
            if job is not None:
                job.checkpoint()
                stage = operation.split(":", 1)[0]
                lease_field = "audio_lease_id" if stage == "series-audio" else "video_lease_id"
                job.record_episode(status="running", lease_id=lease.lease_id, stage=stage, **{lease_field: lease.lease_id})
            return await process(item, lease)
        except _ITEM_ERRORS as exc:
            return exc
        finally:
            current_episode.reset(token)

    while next_item is not None:
        running = {}
        async with exclusive(scheduler, client, base, headers, operation) as lease:
            try:
                while next_item is not None or running:
                    if job is not None and job.cancel_requested:
                        break
                    while next_item is not None and len(running) < limit and not scheduler.rea_drain_requested():
                        task = asyncio.create_task(one(next_item, lease))
                        running[task] = next_item
                        next_item = next(queue, None)
                    if not running:
                        break
                    done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        item = running.pop(task)
                        result[item.episode_id] = task.result()
            finally:
                if running:
                    await asyncio.gather(*running, return_exceptions=True)
        if job is not None:
            job.checkpoint()
    return result


def _audio_marker(audio_root, fingerprint, wanted):
    key = refs.digest(json.dumps([fingerprint, wanted], sort_keys=True))
    return audio_root / f"{key}.json"


async def _prepare_audio(client, base, headers, audio_root, item, wanted):
    marker = _audio_marker(audio_root, item.sha256, wanted)
    item.audio_marker = marker
    if marker.is_file():
        existing = read(marker)
        remote_id = existing.get("job_id") or refs.digest("prepare-audio:" + existing["key"])
        status = await client.get(f"{base}/v1/jobs/{remote_id}", headers=headers)
        if status.is_success:
            active = status.json()
            if active["status"] == "completed":
                item.audio_job_id = remote_id if active["result"]["stems_ready"] else None
                job = current_job.get()
                if job is not None:
                    job.record_remote_job(remote_id, "audio")
                return
        if status.status_code != 404:
            status.raise_for_status()
        if status.is_success and active["status"] in ("failed", "cancelled"):
            await refs.cleanup(client, base, headers, marker)
            marker.unlink(missing_ok=True)

    attempt = read(marker) if marker.exists() else {"key": uuid.uuid4().hex}
    write(marker, attempt)

    async def submit():
        params = {"wait": "false", "idempotency_key": attempt["key"]}
        if item.source["multipart"]:
            with item.path.open("rb") as media:
                return await client.post(base + "/v1/prepare-audio", params=params, headers=headers,
                                         files={"file": (item.path.name, media, "video/mp4")})
        payload = {"server_path": str(item.path)}
        if item.next_audio_path is not None:
            payload["prefetch_server_path"] = str(item.next_audio_path)
        return await client.post(base + "/v1/prepare-audio-json", params=params, headers=headers, json=payload)

    def persist(value):
        write(marker, {**value, "key": attempt["key"], "_complete": "stems_ready" in value})

    try:
        result = await track(client, base, headers, submit, persist, phase="audio")
    except (RuntimeError, asyncio.CancelledError):
        if marker.is_file() and read(marker).get("job_id") is not None:
            await refs.cleanup(client, base, headers, marker)
        raise
    item.audio_job_id = result["job_id"] if result["stems_ready"] else None


async def reconcile_audio(cfg, scheduler):
    root = refs.library_root(cfg)
    base = cfg.rea_video_url.rstrip("/")
    headers = {"X-API-Key": cfg.rea_video_api_key}
    for marker in root.glob("ref-*/.audio-checkpoints/*.json"):
        attempt = read(marker)
        if attempt.get("_complete") or "stems_ready" in attempt:
            continue
        remote_id = attempt.get("job_id") or refs.digest("prepare-audio:" + attempt["key"])
        async with httpx.AsyncClient(timeout=10) as client:
            async with exclusive(scheduler, client, base, headers, "series-audio:reconcile"):
                result = await track(client, base, headers, None, lambda _: None,
                                     job={"job_id": remote_id}, reconcile=True, phase="audio")
            if result.pop("remote_status") == "completed":
                write(marker, {**result, "key": attempt["key"], "_complete": True})
            else:
                write(marker, {**attempt, "job_id": remote_id})
                await refs.cleanup(client, base, headers, marker)


async def collect_series(cfg, scheduler, client, parent, episodes, wanted, *, remember_episode):
    from .rea_series import episode_source

    root = refs.library_root(cfg)
    base = cfg.rea_video_url.rstrip("/")
    header = {"X-API-Key": cfg.rea_video_api_key}
    job = current_job.get()
    result = {}
    audio_root = parent / ".audio-checkpoints"
    wave_size = min(32, max(1, cfg.rea_series_wave_size))
    video_workers = min(4, max(1, cfg.rea_series_video_workers))

    async def video(item, lease):
        cached = await refs.collect(
            cfg, scheduler, client, header, item.path, wanted, **item.source,
            expected_sha=item.sha256, internal=True, staged_lease=lease, prepared_audio_job_id=item.audio_job_id,
        )
        directory, doc = cached
        if not await asyncio.to_thread(refs.verified_revision, directory, doc):
            raise ValueError("Armazenamento não confirmou o SHA-256 das evidências do episódio")
        remember_episode(item.episode_id, doc["variant"]["sha256"])
        if job is not None:
            job.record_episode(status="completed", stage="evidence_saved", evidence_path=directory.relative_to(root).as_posix())
        if item.audio_marker is not None:
            await refs.cleanup(client, base, header, item.audio_marker)
        return cached

    for start in range(0, len(episodes), wave_size):
        async with AsyncExitStack() as local_sources:
            pending = []
            for episode in episodes[start:start + wave_size]:
                token = current_episode.set(episode.episode_id)
                try:
                    if job is not None:
                        job.checkpoint()
                        job.record_episode(stage="preparing")
                    has_source = episode.project_id or episode.server_path or episode.url
                    fingerprint = episode.sha256
                    if has_source:
                        path, opts = await local_sources.enter_async_context(episode_source(cfg, episode))
                        fingerprint = await asyncio.to_thread(refs.sha, path)
                        if episode.sha256 and episode.sha256 != fingerprint:
                            raise ValueError("SHA-256 do episódio diverge do manifesto")
                    match = await asyncio.to_thread(refs.find_episode, root, fingerprint, wanted) if fingerprint else None
                    if match:
                        directory, _doc = match
                        result[episode.episode_id] = match
                        remember_episode(episode.episode_id, fingerprint)
                        marker = _audio_marker(audio_root, fingerprint, wanted)
                        if marker.is_file() and read(marker).get("_complete"):
                            await refs.cleanup(client, base, header, marker)
                        if job is not None:
                            job.record_episode(status="completed", stage="cached",
                                               evidence_path=directory.relative_to(root).as_posix())
                    elif not has_source:
                        raise FileNotFoundError("Sem evidência REA compatível para este SHA-256")
                    else:
                        pending.append(_Work(episode.episode_id, path, opts, fingerprint))
                except _ITEM_ERRORS as exc:
                    result[episode.episode_id] = exc
                finally:
                    current_episode.reset(token)

            if wanted["stems"] and pending:
                audio_root.mkdir(parents=True, exist_ok=True)
                for before, after in zip(pending, pending[1:]):
                    if not before.source["multipart"] and not after.source["multipart"]:
                        before.next_audio_path = after.path

                async def audio(item, _lease):
                    return await _prepare_audio(client, base, header, audio_root, item, wanted)

                prepared = await _run_window(scheduler, client, base, header, f"series-audio:{parent.name}", pending, 1, audio)
                result.update({item_id: value for item_id, value in prepared.items() if isinstance(value, BaseException)})
                pending = [item for item in pending if item.episode_id not in result]
            if pending:
                result.update(await _run_window(
                    scheduler, client, base, header, f"series-video:{parent.name}", pending, video_workers, video,
                ))
    return result
