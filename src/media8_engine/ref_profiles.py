"""Biblioteca de evidências do REA. Cada rN é publicada por rename no mesmo volume."""

import asyncio
import hashlib
import json
import re
import shutil
import uuid
import sqlite3
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

import httpx

from .edit_presets import read, write
from .editorial_schema import asset, pointer
from .job_queue import current_job
from .rea_remote import exclusive, track

TRACKING = {"fbclid", "gclid", "igsh", "si"}
COVERAGE = {"ocr", "stems", "packaging"}
MEDIA_SUFFIXES = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".svg",
    ".wav",
    ".mp3",
    ".ass",
    ".srt",
    ".vtt",
    ".html",
    ".md",
    ".csv",
    ".json",
    ".mp4",
    ".webm",
    ".mov",
}


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def canonical(url):
    parts = urlsplit(url)
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING
    ]
    return urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path,
            urlencode(query),
            parts.fragment,
        )
    )


def publication(info, url):
    stable = info.get("id")
    platform = info.get("platform") or "generic"
    normalized = canonical(info.get("normalized_url") or url)
    requested = urlsplit(canonical(url))
    interval = {
        k: v
        for k, v in parse_qsl(requested.query)
        if k in {"t", "start", "end", "time_continue"}
    }
    if requested.fragment:
        interval["fragment"] = requested.fragment
    return {
        "platform": platform,
        "stable_id": str(stable) if stable else None,
        "original_url": url,
        "canonical_url": normalized,
        "aliases": [url],
        "interval": interval,
    }


def publication_key(pub):
    return json.dumps(
        [pub["platform"], pub["stable_id"] or pub["canonical_url"], pub["interval"]],
        sort_keys=True,
    )


def options(cfg, lang, ocr, stems, packaging):
    return {
        "lang": lang,
        "engine": "hyperframes",
        "ocr": ocr,
        "stems": stems,
        "packaging": packaging,
        "use_vlm": False,
        "memory": False,
        "analyzer": cfg.rea_analyzer_revision,
        "models": cfg.rea_models_revision,
    }


def compatible(saved, wanted):
    return all(
        (not val or saved.get(k) is True) if k in COVERAGE else saved.get(k) == val
        for k, val in wanted.items()
    )


@asynccontextmanager
async def flight(root, key):
    directory = root / ".locks"
    directory.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(directory / (digest(key) + ".sqlite"), timeout=0)
    try:
        while True:
            try:
                db.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc):
                    raise
                await asyncio.sleep(0.05)
        yield
    finally:
        db.close()


def library_root(cfg):
    return cfg.library_dir / "ref-profiles"


def revision_dir(root, profile, revision):
    if (
        not re.fullmatch(r"ref-[a-f0-9]{32}", profile)
        or type(revision) is not int
        or revision < 1
    ):
        raise ValueError("Identificador ou revisão de ref-profile inválido")
    directory = asset(root, f"{profile}/r{revision}")
    if not (directory / "profile.json").is_file():
        raise FileNotFoundError(f"{profile}#r{revision}")
    return directory


def catalog(root, platform=None, stable_id=None, sha256=None):
    items = []
    for path in sorted(root.glob("ref-*/r*/profile.json")):
        doc = read(path)
        doc.setdefault("scope", "single")
        pubs = publications(root, doc)
        if (platform or stable_id) and not any(
            (not platform or p["platform"] == platform)
            and (not stable_id or p["stable_id"] == stable_id)
            for p in pubs
        ):
            continue
        if sha256 and (doc.get("variant") or {}).get("sha256") != sha256:
            continue
        items.append(doc)
    return sorted(items, key=lambda d: (d["id"], d["revision"]))


def publications(root, doc):
    path = root / doc["id"] / "publications.json"
    return (
        read(path)
        if path.is_file()
        else ([doc["publication"]] if doc.get("publication") else [])
    )


def remember(root, doc, pub):
    if not pub:
        return
    pubs = publications(root, doc)
    for entry in pubs:
        if publication_key(entry) == publication_key(pub):
            if pub["original_url"] not in entry["aliases"]:
                entry["aliases"].append(pub["original_url"])
            break
    else:
        pubs.append(pub)
    write(root / doc["id"] / "publications.json", pubs)


def for_publication(root, pub, wanted, variant, refresh=False):
    if refresh or not pub["stable_id"]:
        return None
    for doc in reversed(
        catalog(root, platform=pub["platform"], stable_id=pub["stable_id"])
    ):
        if (
            any(
                publication_key(p) == publication_key(pub)
                for p in publications(root, doc)
            )
            and compatible(doc["options"], wanted)
            and (
                doc["variant"].get("request") == variant
                or variant in variant_aliases(root, doc)["requests"]
            )
        ):
            return doc
    return None


def variant_aliases(root, doc):
    file = root / doc["id"] / ("aliases-" + doc["variant"]["sha256"] + ".json")
    return read(file) if file.is_file() else {"filenames": [], "requests": []}


def remember_variant(root, doc, name, variant):
    names = variant_aliases(root, doc)
    if name not in names["filenames"]:
        names["filenames"].append(name)
    if variant and variant.get("request") not in names["requests"]:
        names["requests"].append(variant["request"])
    write(root / doc["id"] / ("aliases-" + doc["variant"]["sha256"] + ".json"), names)


def bind(cfg, project_id, result):
    if not project_id or "ref_profile" not in result:
        return
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", project_id):
        raise ValueError("ID do projeto inválido")
    from .recipe import publication as recipe_publication
    from .transfer import ensure_project_hot_for_write

    project = ensure_project_hot_for_write(cfg, project_id)
    with recipe_publication(project):
        file = project / "recipe" / "references.json"
        records = read(file) if file.exists() else []
        record = {
            "ref": f"{result['ref_profile']}@1.0.0#r{result['revision']}",
            "sha256": result["breakdown_sha256"],
        }
        if record not in records:
            write(file, records + [record])


def response(root, doc):
    directory = revision_dir(root, doc["id"], doc["revision"])
    return {
        **read(directory / "response.json"),
        "ref_profile": doc["id"],
        "revision": doc["revision"],
        "breakdown_sha256": doc["breakdown_sha256"],
        "agent_index": doc["agent_index"],
    }


def artifact_paths(value, root, *, context=()):
    if isinstance(value, dict):
        for key, child in value.items():
            yield from artifact_paths(child, root, context=(*context, key))
    elif isinstance(value, list):
        for child in value:
            yield from artifact_paths(child, root, context=context)
    elif isinstance(value, str) and context:
        if context[0] in {"source", "platform_meta", "provenance"} or context[-1] in {
            "note",
            "notes",
            "text",
            "summary_text",
            "description",
            "filename",
            "url",
            "title",
        }:
            return
        if "\n" in value or (
            Path(value).suffix.lower() not in MEDIA_SUFFIXES
            and context[0] not in {"files", "artifacts"}
        ):
            return
        if not (
            any(
                k
                in {
                    "assets",
                    "artifacts",
                    "files",
                    "stems",
                    "packaging",
                    "overlays",
                    "frames",
                }
                for k in context
            )
            or context[-1].endswith(("_path", "_file", "_frame"))
        ):
            return
        rel = value
        if context[0] == "stems" and "/" not in rel:
            rel = "stems/" + rel
        if rel == "breakdown.json":
            return
        asset(root, unquote(rel))
        if "%" in rel:
            raise ValueError("Codificação ambígua em caminho do REA")
        yield rel


def agent_index(breakdown):
    index = []
    for topic, value in breakdown.items():
        if topic != "shots":
            index.append(
                {"topic": topic, "kind": "observation", "pointer": pointer(topic)}
            )
            continue
        for i, shot in enumerate(value):
            if not isinstance(shot, dict):
                continue
            common = {
                "shot": shot.get("id", i + 1),
                "start_s": shot.get("start", shot.get("start_s")),
                "end_s": shot.get("end", shot.get("end_s")),
                "frame": shot.get("assets", {}).get("sheet"),
            }
            for key in shot:
                kind = (
                    "correction"
                    if key in {"review", "correction"}
                    else "inference"
                    if key in {"vlm", "classification", "fusion"}
                    else "measurement"
                )
                index.append(
                    {
                        **common,
                        "topic": key,
                        "pointer": f"/shots/{i}" + pointer(key),
                        "kind": kind,
                        "confidence": shot[key].get("confidence")
                        if isinstance(shot[key], dict)
                        else None,
                    }
                )
    return index


def evidence(root, profile, revision, path):
    directory = revision_dir(root, profile, revision)
    value = read(directory / "breakdown.json")
    if path and not path.startswith("/"):
        raise ValueError("JSON Pointer inválido")
    for segment in path.split("/")[1:]:
        key = segment.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list) and re.fullmatch(r"0|[1-9]\d*", key):
            value = value[int(key)]
        elif isinstance(value, dict):
            value = value[key]
        else:
            raise KeyError(path)
    return value


async def download(client, url, headers, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    async with client.stream("GET", url, headers=headers) as remote:
        remote.raise_for_status()
        h = hashlib.sha256()
        size = 0
        with destination.open("wb") as output:
            async for chunk in remote.aiter_bytes():
                h.update(chunk)
                output.write(chunk)
                size += len(chunk)
        declared = remote.headers.get("x-content-sha256")
        length = remote.headers.get("content-length")
        if (declared and declared.lower() != h.hexdigest()) or (
            length
            and not remote.headers.get("content-encoding")
            and int(length) != size
        ):
            raise ValueError("Conteúdo incompleto ou divergente do satélite")
    if sha(destination) != h.hexdigest():
        raise OSError("SHA-256 divergente após gravação")
    return {"sha256": h.hexdigest(), "size": size}


async def cleanup(client, base, headers, marker):
    if not marker.is_file():
        return
    try:
        r = await client.delete(
            base + "/v1/jobs/" + read(marker)["job_id"], headers=headers
        )
        if r.status_code != 404:
            r.raise_for_status()
        marker.unlink()
    except (OSError, httpx.HTTPError):
        return


async def collect(
    cfg,
    gpu_lock,
    client,
    headers,
    path,
    wanted,
    *,
    multipart,
    pub=None,
    variant=None,
    refresh=False,
    internal=False,
    expected_sha=None,
    staged_lease=None,
    prepared_audio_job_id=None,
):
    public_root = library_root(cfg)
    root = public_root / '.episode-evidence' if internal else public_root
    fingerprint = await asyncio.to_thread(sha, path)
    if expected_sha and fingerprint != expected_sha:
        raise ValueError("SHA-256 do episódio diverge do manifesto")
    base = cfg.rea_video_url.rstrip("/")
    async with flight(root, "sha:" + fingerprint):
        if internal and not refresh:
            existing = await asyncio.to_thread(find_episode, public_root, fingerprint, wanted)
            if existing is not None:
                return existing
        by_hash = catalog(root, sha256=fingerprint)
        by_pub = (
            catalog(root, platform=pub["platform"], stable_id=pub["stable_id"])
            if pub and pub["stable_id"]
            else []
        )
        by_pub = [
            d
            for d in by_pub
            if any(
                publication_key(p) == publication_key(pub)
                for p in publications(root, d)
            )
        ]
        profile = (
            by_hash
            or by_pub
            or [
                {
                    "id": "ref-"
                    + digest(publication_key(pub) if pub else fingerprint)[:32]
                }
            ]
        )[0]["id"]
        async with flight(root, "profile:" + profile):
            previous = [d for d in catalog(root) if d["id"] == profile]
            for doc in reversed(previous):
                if (
                    not internal and not refresh
                    and doc["variant"]["sha256"] == fingerprint
                    and compatible(doc["options"], wanted)
                ):
                    remember(root, doc, pub)
                    remember_variant(root, doc, path.name, variant)
                    await cleanup(
                        client,
                        base,
                        headers,
                        revision_dir(root, profile, doc["revision"]) / "cleanup.json",
                    )
                    return response(root, doc)
            parent = root / profile
            key = digest(json.dumps([fingerprint, wanted], sort_keys=True))
            stage = parent / (".staging-" + key)
            stage.mkdir(parents=True, exist_ok=True)
            pending = stage / "pending.json"
            attempt = stage / "attempt.json"
            execution = current_job.get()
            try:
                if pending.is_file() and read(pending).get("_complete"):
                    job = read(pending)
                else:
                    lease_scope = (nullcontext(staged_lease) if staged_lease is not None
                                   else exclusive(gpu_lock, client, base, headers, "decompose:" + path.name))
                    async with lease_scope:
                        if execution is not None and staged_lease is not None:
                            execution.record_episode(lease_id=staged_lease.lease_id)
                        if not attempt.is_file():
                            job_key = execution.job_id if execution else uuid.uuid4().hex
                            write(attempt, {"key": digest(f"{job_key}:{key}"), "staged": staged_lease is not None})
                        remote_attempt = read(attempt)
                        idempotency_key = remote_attempt["key"]
                        config = {k: v for k, v in wanted.items() if k not in {"models", "analyzer"}}
                        if remote_attempt.get("staged"):
                            config.update(staged=True, prepared_audio_job_id=prepared_audio_job_id)

                        async def submit():
                            params = {"wait": "false", "idempotency_key": idempotency_key}
                            if multipart:
                                with path.open("rb") as fh:
                                    return await client.post(
                                        base + "/v1/decompose", params=params, headers=headers,
                                        files={"file": (path.name, fh, "video/mp4")},
                                        data={"config": json.dumps(config)},
                                    )
                            return await client.post(
                                base + "/v1/decompose-json", params=params, headers=headers,
                                json={**config, "server_path": str(path)},
                            )

                        cached_job = read(pending) if pending.is_file() else None
                        if cached_job and execution:
                            execution.record_remote_job(cached_job["job_id"])
                        job = await track(
                            client, base, headers, submit, lambda value: write(pending, value), job=cached_job,
                        )
                        write(pending, {**job, "_complete": True})
            except asyncio.CancelledError:
                await cleanup(client, base, headers, pending)
                shutil.rmtree(stage, ignore_errors=True)
                raise
            except RuntimeError:
                # O satélite confirmou falha ou a perda do job. Uma futura tentativa ganha nova chave.
                await cleanup(client, base, headers, pending)
                pending.unlink(missing_ok=True)
                attempt.unlink(missing_ok=True)
                raise
            if execution is not None and execution.cancellation_pending():
                await cleanup(client, base, headers, pending)
                shutil.rmtree(stage, ignore_errors=True)
                execution.checkpoint()
            endpoint = base + "/v1/jobs/" + job["job_id"]
            try:
                bd = await download(
                    client, endpoint + "/breakdown", headers, stage / "breakdown.json"
                )
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (404, 410):
                    pending.replace(stage / "expired.json")
                    attempt.unlink(missing_ok=True)
                raise
            breakdown = read(stage / "breakdown.json")
            if not isinstance(breakdown, dict) or not isinstance(
                breakdown.get("shots"), list
            ):
                raise ValueError("breakdown inválido ou incompleto")
            files = {}
            paths = set(artifact_paths(breakdown, stage))
            for field in ("files", "artifacts", "outputs"):
                paths.update(
                    artifact_paths(job.get(field, []), stage, context=("files",))
                )
            # Relatórios gerados pelo REA podem existir sem aparecer no breakdown.
            optional = {"report.md", "report.html"} - paths
            paths.update(optional)
            for rel in sorted(paths):
                dest = asset(stage / "files", rel)
                try:
                    info = await download(
                        client,
                        endpoint + "/files/" + quote(rel, safe="/"),
                        headers,
                        dest,
                    )
                except httpx.HTTPStatusError as exc:
                    if rel in optional and exc.response.status_code == 404:
                        continue
                    raise
                files[rel] = {**info, "path": "files/" + rel}
            summary = await client.get(endpoint + "/summary", headers=headers)
            summary.raise_for_status()
            (stage / "summary.txt").write_bytes(summary.content)
            write(stage / "files.json", files)
            revision = max((d["revision"] for d in previous), default=0) + 1
            doc = {
                "schema_version": 1,
                "type": "ref-profile",
                "scope": "single",
                "id": profile,
                "version": "1.0.0",
                "revision": revision,
                "created_at": datetime.now(UTC).isoformat(),
                "publication": pub,
                "variant": {
                    "sha256": fingerprint,
                    "filename": path.name,
                    "source": "url" if pub else "upload",
                    **(variant or {}),
                },
                "options": wanted,
                "analyzer": breakdown.get("tool", {}),
                "model_manifest": "models.json",
                "breakdown": "breakdown.json",
                "breakdown_sha256": bd["sha256"],
                "artifact_manifest": "files.json",
                "artifact_manifest_sha256": sha(stage / "files.json"),
                "agent_index": agent_index(breakdown),
                "status": "ready",
            }
            write(
                stage / "models.json",
                {
                    "revision": wanted["models"],
                    "analysis": breakdown.get("analysis", {}),
                },
            )
            write(stage / "response.json", {k: v for k, v in job.items() if k != "_complete"})
            write(stage / "profile.json", doc)
            write(stage / "cleanup.json", {"job_id": job["job_id"]})
            final = parent / f"r{revision}"
            if execution is not None and execution.cancellation_pending():
                await cleanup(client, base, headers, pending)
                shutil.rmtree(stage, ignore_errors=True)
                execution.checkpoint()
            stage.rename(final)
            if execution is not None and not internal:
                execution.committed = True
            if internal:
                await cleanup(client, base, headers, final / "cleanup.json")
                return final, doc
            remember(root, doc, pub)
            remember_variant(root, doc, path.name, variant)
            await cleanup(client, base, headers, final / "cleanup.json")
            return response(root, doc)


def verified_revision(directory, document):
    try:
        breakdown = directory / "breakdown.json"
        if sha(breakdown) != document["breakdown_sha256"] or not isinstance(read(breakdown).get("shots"), list):
            return False
        manifest = directory / "files.json"
        if sha(manifest) != document["artifact_manifest_sha256"]:
            return False
        return all(
            (path := asset(directory, item["path"])).stat().st_size == item["size"]
            and sha(path) == item["sha256"]
            for item in read(manifest).values()
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def find_episode(public_root, fingerprint, wanted):
    for source in (public_root / ".episode-evidence", public_root):
        for document in reversed(catalog(source, sha256=fingerprint)):
            if document["scope"] == "single" and compatible(document["options"], wanted):
                directory = revision_dir(source, document["id"], document["revision"])
                if verified_revision(directory, document):
                    return directory, document
    return None


async def reconcile_remote(cfg, gpu_lock):
    """Resolve o aceite remoto interrompido antes de voltar a admitir trabalho."""
    root = library_root(cfg)
    attempts = [
        *root.glob("ref-*/.staging-*/attempt.json"),
        *(root / ".episode-evidence").glob("ref-*/.staging-*/attempt.json"),
    ]
    for attempt in attempts:
        stage = attempt.parent
        pending = stage / "pending.json"
        job = read(pending) if pending.is_file() else None
        if job and job.get("_complete"):
            continue
        attempt_data = read(attempt)
        remote_id = job["job_id"] if job else digest("decompose:" + attempt_data["key"])
        if not job and attempt_data.get("staged"):
            remote_id = remote_id[:32]
        headers = {"X-API-Key": cfg.rea_video_api_key}
        base = cfg.rea_video_url.rstrip("/")
        async with httpx.AsyncClient(timeout=10) as client:
            async with exclusive(gpu_lock, client, base, headers, "reconcile:" + remote_id):
                result = await track(
                    client, base, headers, None, lambda _: None,
                    job={"job_id": remote_id}, reconcile=True,
                )
        if result.pop("remote_status") == "completed":
            write(pending, {**result, "_complete": True})
        else:
            shutil.rmtree(stage, ignore_errors=True)


async def retry_cleanup(cfg, doc):
    marker = (
        revision_dir(library_root(cfg), doc["id"], doc["revision"]) / "cleanup.json"
    )
    if marker.exists():
        async with httpx.AsyncClient(timeout=30) as client:
            await cleanup(
                client,
                cfg.rea_video_url.rstrip("/"),
                {"X-API-Key": cfg.rea_video_api_key},
                marker,
            )
