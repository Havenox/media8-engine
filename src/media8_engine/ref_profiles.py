"""Biblioteca de evidências do REA. Cada rN é publicada por rename no mesmo volume."""

import asyncio
import hashlib
import json
import re
import sqlite3
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

import httpx

from .edit_presets import read, write
from .editorial_schema import asset, pointer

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
        pubs = publications(root, doc)
        if (platform or stable_id) and not any(
            (not platform or p["platform"] == platform)
            and (not stable_id or p["stable_id"] == stable_id)
            for p in pubs
        ):
            continue
        if sha256 and doc["variant"]["sha256"] != sha256:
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
):
    root = library_root(cfg)
    fingerprint = await asyncio.to_thread(sha, path)
    base = cfg.rea_video_url.rstrip("/")
    async with flight(root, "sha:" + fingerprint):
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
                    not refresh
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
            if pending.exists():
                job = read(pending)
            else:
                config = {
                    k: v for k, v in wanted.items() if k not in {"models", "analyzer"}
                }
                async with gpu_lock.hold(
                    owner="media8-engine",
                    service="rea-video",
                    operation="decompose:" + path.name,
                ):
                    if multipart:
                        with path.open("rb") as fh:
                            r = await client.post(
                                base + "/v1/decompose?wait=true",
                                headers=headers,
                                files={"file": (path.name, fh, "video/mp4")},
                                data={"config": json.dumps(config)},
                            )
                    else:
                        r = await client.post(
                            base + "/v1/decompose-json?wait=true",
                            headers=headers,
                            json={**config, "server_path": str(path)},
                        )
                    r.raise_for_status()
                    job = r.json()
                if not re.fullmatch(r"[A-Za-z0-9_-]+", job.get("job_id", "")):
                    raise ValueError("REA não retornou ID de job válido")
                write(pending, job)
            endpoint = base + "/v1/jobs/" + job["job_id"]
            try:
                bd = await download(
                    client, endpoint + "/breakdown", headers, stage / "breakdown.json"
                )
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in (404, 410):
                    pending.replace(stage / "expired.json")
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
            write(stage / "response.json", job)
            write(stage / "profile.json", doc)
            write(stage / "cleanup.json", {"job_id": job["job_id"]})
            final = parent / f"r{revision}"
            stage.rename(final)
            remember(root, doc, pub)
            remember_variant(root, doc, path.name, variant)
            await cleanup(client, base, headers, final / "cleanup.json")
            return response(root, doc)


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
