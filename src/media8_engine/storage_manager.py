"""Gerenciador explícito de Storage Tiering (HOT / WARM / COLD / PURGE_TOTAL + hydrate).

Suporta backend local-ssd e backend S3 agnóstico (RustFS, AWS S3, Cloudflare R2, etc.)
com política rigorosa de movimentação única ("mover e apagar origem apenas após validação
de contagem, tamanho e SHA-256 no destino").
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import time
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from media8_engine.config import Settings
from .storage_guard import StorageUnavailable, fence
from .storage_v2 import StorageV2, assert_no_inbox_dependents, prefix as v2_prefix

TierState = Literal["HOT", "WARM", "COLD"]

_WARM_SUBDIRS: tuple[str, ...] = ("recipe", "derived", "hf", "renders")
_ALL_SUBDIRS: tuple[str, ...] = ("inbox", "derived", "recipe", "hf", "renders")
_MULTIPART_THRESHOLD = 16 * 1024 * 1024
_MULTIPART_CHUNK = 16 * 1024 * 1024


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _is_s3_backend(settings: Settings) -> bool:
    mode = (settings.storage_backend or "").strip().lower()
    if mode == "s3":
        return True
    if mode == "local-ssd":
        return False
    raise ValueError(f"storage_backend inválido: {settings.storage_backend!r} (esperado 'local-ssd' ou 's3')")


def _create_s3_client(settings: Settings, *, catalog_only: bool = False) -> Any:
    endpoint = settings.s3_endpoint.strip()
    access_key = settings.s3_access_key.strip()
    secret_key = settings.s3_secret_key.strip()
    warm_bucket = settings.s3_bucket_warm.strip()
    cold_bucket = settings.s3_bucket_cold.strip()
    if not endpoint or not access_key or not secret_key:
        raise RuntimeError("STORAGE_BACKEND=s3 requer S3_ENDPOINT, S3_ACCESS_KEY e S3_SECRET_KEY configurados")
    if not warm_bucket or not cold_bucket:
        raise RuntimeError("STORAGE_BACKEND=s3 requer S3_BUCKET_WARM e S3_BUCKET_COLD configurados")

    import boto3
    from botocore.config import Config

    cfg = Config(
        connect_timeout=5,
        read_timeout=10 if catalog_only else 60,
        signature_version="s3v4",
        s3={"addressing_style": "path" if settings.s3_force_path_style else "virtual"},
        retries={"max_attempts": 1 if catalog_only else 3, "mode": "standard"},
    )
    return boto3.session.Session().client(
        "s3",
        endpoint_url=endpoint,
        region_name=(settings.s3_region.strip() or "us-east-1"),
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=cfg,
    )


def _close_s3_client(client: Any | None) -> None:
    if client is None:
        return
    closer = getattr(client, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:
            pass


@contextmanager
def _managed_s3_client(
    settings: Settings,
    s3_client: Any | None = None,
    *,
    catalog_only: bool = False,
):
    if s3_client is not None:
        yield s3_client
        return
    if catalog_only:
        try:
            client = _create_s3_client(settings, catalog_only=True)
        except TypeError:
            client = _create_s3_client(settings)
    else:
        client = _create_s3_client(settings)
    try:
        yield client
    finally:
        _close_s3_client(client)


def _s3_probe_client(settings: Settings, s3_client: Any | None) -> Any:
    if s3_client is not None:
        return s3_client
    try:
        return _create_s3_client(settings, catalog_only=True)
    except TypeError:
        return _create_s3_client(settings)


def _s3_transfer_config() -> Any:
    from boto3.s3.transfer import TransferConfig

    return TransferConfig(
        multipart_threshold=_MULTIPART_THRESHOLD,
        multipart_chunksize=_MULTIPART_CHUNK,
        max_concurrency=4,
    )


def _s3_bucket_for_tier(settings: Settings, tier: TierState) -> str:
    if tier == "WARM":
        return settings.s3_bucket_warm.strip()
    if tier == "COLD":
        return settings.s3_bucket_cold.strip()
    raise ValueError(f"Tier {tier!r} não utiliza bucket S3")


def _project_paths(settings: Settings, project_id: str) -> dict[str, Path]:
    if not project_id or any(c in project_id for c in ("/", "\\", "..")):
        raise ValueError(f"project_id inválido: {project_id!r}")
    return {
        "hot": settings.projects_dir / project_id,
        "warm": settings.archive_warm_dir / project_id,
        "cold": settings.archive_cold_dir / project_id,
    }


def _s3_list_objects(client: Any, bucket: str, prefix: str) -> list[dict[str, Any]]:
    paginator = client.get_paginator("list_objects_v2")
    items: list[dict[str, Any]] = []
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []) or []:
            key = obj["Key"]
            if key.endswith("/"):
                continue
            items.append({"Key": key, "Size": int(obj["Size"]), "ETag": obj.get("ETag", "")})
    return items


def _s3_prefix_exists(client: Any, bucket: str, project_id: str) -> bool:
    resp = client.list_objects_v2(Bucket=bucket, Prefix=f"{project_id}/", MaxKeys=1)
    return bool(resp.get("Contents"))


def _s3_list_project_prefixes(client: Any, bucket: str) -> list[str]:
    paginator = client.get_paginator("list_objects_v2")
    prefixes: list[str] = []
    for page in paginator.paginate(Bucket=bucket, Delimiter="/"):
        for cp in page.get("CommonPrefixes", []) or []:
            name = cp["Prefix"].rstrip("/")
            if name and not name.startswith("."):
                prefixes.append(name)
    return sorted(prefixes)


def _s3_delete_prefix_verified(client: Any, bucket: str, project_id: str) -> tuple[int, int]:
    objects = _s3_list_objects(client, bucket, f"{project_id}/")
    if not objects:
        return 0, 0
    total_bytes = sum(o["Size"] for o in objects)
    keys = [o["Key"] for o in objects]
    for idx in range(0, len(keys), 1000):
        batch = [{"Key": k} for k in keys[idx : idx + 1000]]
        resp = client.delete_objects(Bucket=bucket, Delete={"Objects": batch, "Quiet": False})
        errs = resp.get("Errors") or []
        if errs:
            raise RuntimeError(f"Falha ao remover objetos em s3://{bucket}/{project_id}/: {errs}")
    if _s3_prefix_exists(client, bucket, project_id):
        raise RuntimeError(f"Objetos residuais permaneceram em s3://{bucket}/{project_id}/ após delete")
    return len(keys), total_bytes


def _locate_project(
    settings: Settings,
    project_id: str,
    *,
    s3_client: Any | None = None,
) -> tuple[TierState, Path | None, Literal["local", "s3"]] | None:
    paths = _project_paths(settings, project_id)
    if paths["hot"].exists():
        return "HOT", paths["hot"], "local"

    if _is_s3_backend(settings):
        with _managed_s3_client(settings, s3_client) as client:
            if _s3_prefix_exists(client, settings.s3_bucket_warm.strip(), project_id):
                return "WARM", None, "s3"
            if _s3_prefix_exists(client, settings.s3_bucket_cold.strip(), project_id):
                return "COLD", None, "s3"

    for tier, p in (("WARM", paths["warm"]), ("COLD", paths["cold"])):
        if p.exists():
            return tier, p, "local"
    return None


def _ensure_inbox_manifest(proj_dir: Path) -> list[dict[str, Any]]:
    manifest_path = proj_dir / "recipe" / "inbox_manifest.json"
    inbox = proj_dir / "inbox"
    records: list[dict[str, Any]] = []
    if inbox.is_dir():
        for f in sorted(p for p in inbox.rglob("*") if p.is_file()):
            records.append(
                {
                    "rel_path": f.relative_to(inbox).as_posix(),
                    "size_bytes": f.stat().st_size,
                    "sha256": _sha256(f),
                }
            )
    if records:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps({"files": records, "updated_at": time.time()}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return records
    if manifest_path.is_file():
        return json.loads(manifest_path.read_text(encoding="utf-8")).get("files", [])
    if inbox.is_dir():
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps({"files": [], "updated_at": time.time()}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    return []


def _s3_status_from_objects(
    settings: Settings,
    project_id: str,
    tier: TierState,
    bucket: str,
    objects: list[dict[str, Any]],
) -> dict[str, Any]:
    prefix = f"{project_id}/"
    sums = {"inbox": 0, "derived": 0, "recipe": 0, "hf": 0, "renders": 0}
    total_b = 0
    has_hf_index = False
    for obj in objects:
        size = int(obj["Size"])
        total_b += size
        rel = obj["Key"][len(prefix) :] if obj["Key"].startswith(prefix) else obj["Key"]
        if rel == "hf/index.html":
            has_hf_index = True
        top = rel.split("/", 1)[0]
        if top in sums:
            sums[top] += size
        if rel.startswith("hf/renders/"):
            sums["renders"] += size
    return {
        "project_id": project_id,
        "tier": tier,
        "path": f"s3://{bucket}/{project_id}",
        "backend": "s3",
        "object_count": len(objects),
        "total_mb": round(total_b / (1024 * 1024), 2),
        "breakdown_mb": {k: round(v / (1024 * 1024), 2) for k, v in sums.items()},
        "has_hf_index": has_hf_index,
        "studio_url": None,
    }


def _local_project_dirs(root: Path):
    try:
        with os.scandir(root) as entries:
            candidates = sorted(entries, key=lambda entry: entry.name)
    except OSError:
        return
    for entry in candidates:
        try:
            if not entry.name.startswith(".") and entry.is_dir():
                yield Path(entry.path)
        except OSError:
            continue


def _local_project_status(settings, project_id, tier, root, *, include_sizes):
    sums = dict.fromkeys(_ALL_SUBDIRS, 0)
    total = 0
    unreadable = set()
    index_parts = ("hf", "index.html")
    has_index = False

    if include_sizes:
        pending = [(root, (), None)]
        while pending:
            directory, parents, scoped_alias = pending.pop()
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        parts = (*parents, entry.name)
                        try:
                            metadata = entry.stat(follow_symlinks=False)
                            symbolic = stat.S_ISLNK(metadata.st_mode)
                            if symbolic:
                                metadata = entry.stat()
                            if stat.S_ISDIR(metadata.st_mode):
                                if not symbolic:
                                    pending.append((entry.path, parts, scoped_alias))
                                elif parts == ("hf", "renders"):
                                    pending.append((entry.path, parts, "renders"))
                                elif len(parts) == 1 and parts[0] in sums:
                                    pending.append((entry.path, parts, parts[0]))
                            if not stat.S_ISREG(metadata.st_mode):
                                continue
                        except OSError:
                            unreadable.add(parts)
                            continue
                        if parts == index_parts:
                            has_index = True
                        # Independent legacy breakdowns followed a symlink at their scope root.
                        if scoped_alias is None:
                            total += metadata.st_size
                        scope = scoped_alias or (parts[0] if len(parts) > 1 else None)
                        if scope in sums:
                            sums[scope] += metadata.st_size
                        if scope == "hf" and len(parts) > 2 and parts[:2] == ("hf", "renders"):
                            sums["renders"] += metadata.st_size
            except OSError:
                unreadable.add(parents)
    else:
        try:
            has_index = stat.S_ISREG((root / "hf" / "index.html").stat().st_mode)
        except FileNotFoundError:
            pass
        except OSError:
            unreadable.add(index_parts)

    item = {
        "project_id": project_id, "tier": tier, "path": str(root),
        "backend": "local-ssd" if tier == "HOT" or not _is_s3_backend(settings) else settings.storage_backend,
        "has_hf_index": has_index,
        "studio_url": f"{settings.hf_studio_url.rstrip('/')}/#project/{project_id}" if tier == "HOT" and has_index else None,
    }
    if include_sizes:
        item.update(total_mb=round(total / (1024 * 1024), 2),
                    breakdown_mb={key: round(size / (1024 * 1024), 2) for key, size in sums.items()})
    else:
        item.update(total_mb=None, breakdown_mb=None, sizes_included=False)
    if unreadable:
        item.update(sizes_partial=include_sizes, unreadable_entries=len(unreadable))
    return item


def _remote_projects(settings, client, seen, tier, include_sizes):
    output = []
    service = StorageV2(settings, client)
    for record in service.catalog.active():
        slug = record["slug"]
        if slug not in seen:
            if tier in ("all", record["tier"].lower()):
                output.append(_v2_status(service, record, include_sizes=include_sizes))
            seen.add(slug)
    for remote_tier in ("WARM", "COLD"):
        if tier == "warm" and remote_tier == "COLD":
            break
        bucket = _s3_bucket_for_tier(settings, remote_tier)
        for slug in _s3_list_project_prefixes(client, bucket):
            if slug in seen or slug == "v2":
                continue
            if tier in ("all", remote_tier.lower()):
                if include_sizes:
                    objects = _s3_list_objects(client, bucket, f"{slug}/")
                    if not objects:
                        continue
                    item = _s3_status_from_objects(settings, slug, remote_tier, bucket, objects)
                else:
                    key = f"{slug}/hf/index.html"
                    page = client.list_objects_v2(Bucket=bucket, Prefix=key, MaxKeys=1)
                    item = {
                        "project_id": slug, "tier": remote_tier, "path": f"s3://{bucket}/{slug}",
                        "backend": "s3", "studio_url": None,
                        "has_hf_index": any(obj["Key"] == key for obj in page.get("Contents", [])),
                        "sizes_included": False, "total_mb": None, "breakdown_mb": None,
                    }
                output.append(item)
            seen.add(slug)
    return output


def project_catalog(settings: Settings, *, tier: Literal["all", "hot", "warm", "cold"] = "hot",
                    include_sizes: bool = True, s3_client: Any | None = None,
                    allow_degraded: bool = True) -> dict[str, Any]:
    from botocore.exceptions import BotoCoreError, ClientError

    hot = list(_local_project_dirs(settings.projects_dir))
    seen = {path.name for path in hot}
    projects = []
    if tier in ("all", "hot"):
        projects.extend(_local_project_status(settings, path.name, "HOT", path, include_sizes=include_sizes)
                        for path in hot)
    response = {"projects": projects}
    if tier == "hot":
        return response
    if _is_s3_backend(settings):
        remote_seen = seen.copy()
        try:
            with _managed_s3_client(settings, s3_client, catalog_only=True) as client:
                remote = _remote_projects(settings, client, remote_seen, tier, include_sizes)
        except (BotoCoreError, ClientError, OSError, RuntimeError):
            if not allow_degraded:
                raise
            response.update(degraded=True, unavailable_tiers=["WARM", "COLD"],
                            storage_warning="Catálogo S3 indisponível. A listagem contém apenas projetos locais.")
        else:
            projects.extend(remote)
            seen = remote_seen
    for local_tier, root in (("WARM", settings.archive_warm_dir), ("COLD", settings.archive_cold_dir)):
        for path in _local_project_dirs(root):
            if path.name not in seen:
                if tier in ("all", local_tier.lower()):
                    projects.append(_local_project_status(settings, path.name, local_tier, path, include_sizes=include_sizes))
                seen.add(path.name)
    return response


def list_all_projects(settings: Settings, *, s3_client: Any | None = None) -> list[dict[str, Any]]:
    return project_catalog(settings, tier="all", s3_client=s3_client, allow_degraded=False)["projects"]


def project_storage_status(
    settings: Settings,
    project_id: str,
    *,
    located: tuple[TierState, Path | None, Literal["local", "s3"]] | None = None,
    s3_client: Any | None = None,
) -> dict[str, Any]:
    hot_path = _project_paths(settings, project_id)["hot"]
    if located is None and hot_path.exists():
        return _local_project_status(settings, project_id, "HOT", hot_path, include_sizes=True)
    if located is not None and located[2] == "local":
        assert located[1] is not None
        return _local_project_status(settings, project_id, located[0], located[1], include_sizes=True)

    if _is_s3_backend(settings):
        from .storage_catalog import Catalog

        with _managed_s3_client(settings, s3_client) as client:
            if located is None:
                if records := Catalog(settings.state_dir).active(project_id):
                    service = StorageV2(settings, client)
                    return _v2_status(service, records[0])
            loc = located or _locate_project(settings, project_id, s3_client=client)
            if loc is None:
                raise FileNotFoundError(f"Projeto não encontrado em HOT/WARM/COLD: {project_id}")
            tier, root, kind = loc
            if kind == "s3":
                bucket = _s3_bucket_for_tier(settings, tier)
                objects = _s3_list_objects(client, bucket, f"{project_id}/")
                if not objects:
                    raise FileNotFoundError(f"Projeto sem objetos em s3://{bucket}/{project_id}")
                return _s3_status_from_objects(settings, project_id, tier, bucket, objects)
            assert root is not None
            return _local_project_status(settings, project_id, tier, root, include_sizes=True)

    loc = located or _locate_project(settings, project_id)
    if loc is None:
        raise FileNotFoundError(f"Projeto não encontrado em HOT/WARM/COLD: {project_id}")
    tier, root, kind = loc
    assert root is not None
    return _local_project_status(settings, project_id, tier, root, include_sizes=True)


def _v2_status(service, record, *, include_sizes=True):
    manifest = service.manifest(record)
    bucket = service.bucket(record["tier"])
    root = v2_prefix(record["slug"], record["snapshot_id"], record["tier"])
    if not include_sizes:
        return {
            "project_id": record["slug"], "tier": record["tier"], "backend": "s3",
            "path": f"s3://{bucket}/{root.rstrip('/')}", "storage_format": "v2",
            "generation_id": record["snapshot_id"], "studio_url": None,
            "has_hf_index": any(e["type"] == "file" and e["path"] == "hf/index.html"
                                for e in manifest["entries"]),
            "sizes_included": False, "total_mb": None, "breakdown_mb": None,
        }
    logical = [{"Key": record["slug"] + "/" + e["path"], "Size": e["size"]}
               for e in manifest["entries"] if e["type"] == "file"]
    result = _s3_status_from_objects(service.settings, record["slug"], record["tier"], bucket, logical)
    return {**result, "path": f"s3://{bucket}/{root.rstrip('/')}", "storage_format": "v2",
            "generation_id": record["snapshot_id"], "object_count": 3 + len({
                e["sha256"] for e in manifest["entries"] if e.get("storage") == "blob"
            })}


def _copy_tree_if_exists(src: Path, dst: Path) -> None:
    if src.exists():
        shutil.copytree(src, dst, dirs_exist_ok=True)


def _stage_local_snapshot(
    src_dir: Path,
    stage_dir: Path,
    *,
    target_tier: TierState,
    prev_tier: TierState,
    keep_renders_in_cold: bool,
) -> None:
    shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)
    if target_tier == "WARM":
        for folder in _WARM_SUBDIRS:
            _copy_tree_if_exists(src_dir / folder, stage_dir / folder)
    elif target_tier == "COLD":
        _copy_tree_if_exists(src_dir / "recipe", stage_dir / "recipe")
        if keep_renders_in_cold:
            _copy_tree_if_exists(src_dir / "renders", stage_dir / "renders")
            _copy_tree_if_exists(src_dir / "hf" / "renders", stage_dir / "renders")
    else:
        shutil.copytree(src_dir, stage_dir, dirs_exist_ok=True)
        for sub in _ALL_SUBDIRS:
            (stage_dir / sub).mkdir(parents=True, exist_ok=True)

    (stage_dir / "recipe").mkdir(parents=True, exist_ok=True)
    (stage_dir / "recipe" / "storage_state.json").write_text(
        json.dumps(
            {
                "tier": target_tier,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "prev": prev_tier,
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def _s3_download_prefix_verified(
    client: Any,
    bucket: str,
    project_id: str,
    dest_dir: Path,
    *,
    only_subpaths: tuple[str, ...] | None = None,
    exact_subpaths: bool = False,
) -> dict[str, Any]:
    transfer_cfg = _s3_transfer_config()
    prefix = f"{project_id}/"
    objects = _s3_list_objects(client, bucket, prefix)
    if not objects:
        raise FileNotFoundError(f"Nenhum objeto encontrado em s3://{bucket}/{project_id}/")

    shutil.rmtree(dest_dir, ignore_errors=True)
    dest_dir.mkdir(parents=True, exist_ok=True)

    downloaded_count = 0
    downloaded_bytes = 0
    for obj in objects:
        key = obj["Key"]
        rel = key[len(prefix) :] if key.startswith(prefix) else key
        rel_path = Path(rel)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise ValueError(f"Chave S3 insegura recusada: {key!r}")
        if only_subpaths is not None:
            included = any(rel.startswith(path + "/") for path in only_subpaths)
            if not included and (exact_subpaths or not rel.startswith("hf/renders/")):
                continue

        out_file = (dest_dir / rel_path).resolve()
        if dest_dir.resolve() not in out_file.parents:
            raise ValueError(f"Destino fora do projeto recusado: {out_file}")
        out_file.parent.mkdir(parents=True, exist_ok=True)

        head = client.head_object(Bucket=bucket, Key=key)
        expected_size = int(head["ContentLength"])
        expected_sha = (head.get("Metadata") or {}).get("sha256")

        client.download_file(bucket, key, str(out_file), Config=transfer_cfg)
        got_size = out_file.stat().st_size
        if got_size != expected_size:
            raise RuntimeError(
                f"Falha de integridade após download em {rel}: esperado={expected_size}, obtido={got_size}"
            )
        if expected_sha:
            got_sha = _sha256(out_file)
            if got_sha != expected_sha:
                raise RuntimeError(
                    f"Checksum SHA-256 divergente após download de {rel}: esperado={expected_sha}, obtido={got_sha}"
                )
        downloaded_count += 1
        downloaded_bytes += got_size

    # Quando baixamos o snapshot completo do projeto, validar também o transfer_manifest.json completo
    manifest_file = dest_dir / "recipe" / "transfer_manifest.json"
    if only_subpaths is None and manifest_file.is_file():
        manifest_data = json.loads(manifest_file.read_text(encoding="utf-8"))
        for entry in manifest_data.get("files", []):
            fp = dest_dir / entry["rel_path"]
            if not fp.is_file():
                raise RuntimeError(f"Arquivo ausente do manifesto após download S3: {entry['rel_path']}")
            if fp.stat().st_size != int(entry["size_bytes"]):
                raise RuntimeError(f"Tamanho divergente vs manifesto em {entry['rel_path']}")
            if _sha256(fp) != entry["sha256"]:
                raise RuntimeError(f"SHA-256 divergente vs manifesto em {entry['rel_path']}")

    return {
        "files_verified": downloaded_count,
        "bytes_verified": downloaded_bytes,
    }


def _transition_local_only(
    settings: Settings,
    project_id: str,
    cur_tier: TierState,
    cur_dir: Path,
    target_tier: TierState,
    *,
    keep_renders_in_cold: bool,
) -> dict[str, Any]:
    paths = _project_paths(settings, project_id)
    target_dir = paths[target_tier.lower()]
    before_mb = round(_dir_size_bytes(cur_dir) / (1024 * 1024), 2)
    _ensure_inbox_manifest(cur_dir)

    tmp = target_dir.with_name(f".{project_id}.moving")
    _stage_local_snapshot(
        cur_dir,
        tmp,
        target_tier=target_tier,
        prev_tier=cur_tier,
        keep_renders_in_cold=keep_renders_in_cold,
    )
    if target_dir.exists():
        shutil.rmtree(target_dir)
    tmp.replace(target_dir)
    shutil.rmtree(cur_dir)

    after_status = project_storage_status(settings, project_id)
    return {
        "changed": True,
        "from_tier": cur_tier,
        "to_tier": target_tier,
        "before_mb": before_mb,
        "saved_mb": round(max(0.0, before_mb - after_status["total_mb"]), 2),
        **after_status,
    }


def _transition_legacy(
    settings: Settings,
    project_id: str,
    target_tier: TierState,
    *,
    keep_renders_in_cold: bool = True,
    s3_client: Any | None = None,
) -> dict[str, Any]:
    use_s3 = _is_s3_backend(settings)
    if use_s3 and target_tier != "HOT":
        raise ValueError("Em S3, o caminho legado só restaura para HOT")
    with ExitStack() as stack:
        client = stack.enter_context(_managed_s3_client(settings, s3_client)) if use_s3 else None
        return _transition_legacy_impl(
            settings,
            project_id,
            target_tier,
            keep_renders_in_cold=keep_renders_in_cold,
            use_s3=use_s3,
            client=client,
        )


def _transition_legacy_impl(
    settings: Settings,
    project_id: str,
    target_tier: TierState,
    *,
    keep_renders_in_cold: bool,
    use_s3: bool,
    client: Any | None,
) -> dict[str, Any]:

    loc = _locate_project(settings, project_id, s3_client=client)
    if loc is None:
        raise FileNotFoundError(f"Projeto não encontrado: {project_id}")
    cur_tier, cur_dir, cur_kind = loc
    if cur_tier == target_tier:
        return {
            "changed": False,
            "reason": f"Projeto já está em {target_tier}",
            **project_storage_status(settings, project_id, located=loc, s3_client=client),
        }

    if not use_s3 and cur_kind == "local":
        assert cur_dir is not None
        return _transition_local_only(
            settings,
            project_id,
            cur_tier,
            cur_dir,
            target_tier,
            keep_renders_in_cold=keep_renders_in_cold,
        )

    assert client is not None
    before_status = project_storage_status(settings, project_id, located=loc, s3_client=client)
    before_mb = float(before_status["total_mb"])
    stage_root = settings.m8_studio_data / ".staging"
    stage_root.mkdir(parents=True, exist_ok=True)
    stage_dir = stage_root / f"{project_id}_{uuid.uuid4().hex[:8]}"

    integrity: dict[str, Any] = {}
    try:
        # 1. Preparar origem em staging local (ou direto) mantendo origem 100% intacta durante transferência
        if cur_kind == "local":
            assert cur_dir is not None
            _ensure_inbox_manifest(cur_dir)
            _stage_local_snapshot(
                cur_dir,
                stage_dir,
                target_tier=target_tier,
                prev_tier=cur_tier,
                keep_renders_in_cold=keep_renders_in_cold,
            )
        else:
            src_bucket = _s3_bucket_for_tier(settings, cur_tier)
            raw_dl = stage_root / f"{project_id}_dl_{uuid.uuid4().hex[:8]}"
            try:
                dl_info = _s3_download_prefix_verified(client, src_bucket, project_id, raw_dl)
                _stage_local_snapshot(
                    raw_dl,
                    stage_dir,
                    target_tier=target_tier,
                    prev_tier=cur_tier,
                    keep_renders_in_cold=keep_renders_in_cold,
                )
                integrity["download"] = dl_info
            finally:
                shutil.rmtree(raw_dl, ignore_errors=True)

        # 2. Escrever/validar destino e só então remover origem
        hot_dir = _project_paths(settings, project_id)["hot"]
        if hot_dir.exists():
            raise FileExistsError(f"Destino HOT já existe em {hot_dir}")
        restoring_dir = hot_dir.with_name(f".{project_id}.restoring")
        shutil.rmtree(restoring_dir, ignore_errors=True)
        shutil.move(str(stage_dir), str(restoring_dir))
        (restoring_dir / "recipe" / "transfer_manifest.json").unlink(missing_ok=True)
        restoring_dir.replace(hot_dir)
        if not hot_dir.is_dir():
            raise RuntimeError(f"Falha ao materializar projeto restaurado em {hot_dir}")

        if cur_kind == "s3":
            src_bucket = _s3_bucket_for_tier(settings, cur_tier)
            deleted_cnt, deleted_b = _s3_delete_prefix_verified(client, src_bucket, project_id)
            integrity["source_removed"] = {"bucket": src_bucket, "objects": deleted_cnt, "bytes": deleted_b}
        elif cur_dir is not None and cur_dir != hot_dir:
            shutil.rmtree(cur_dir)

    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)

    after_status = project_storage_status(settings, project_id, s3_client=client)
    return {
        "changed": True,
        "from_tier": cur_tier,
        "to_tier": target_tier,
        "before_mb": before_mb,
        "saved_mb": round(max(0.0, before_mb - after_status["total_mb"]), 2),
        "integrity": integrity,
        **after_status,
    }


def transition_tier(
    settings: Settings,
    project_id: str,
    target_tier: TierState,
    *,
    keep_renders_in_cold: bool = True,
    s3_client: Any | None = None,
) -> dict[str, Any]:
    from .drive_catalog import recover_for_transition

    if target_tier not in ("HOT", "WARM", "COLD"):
        raise ValueError("Tier inválido")
    if not _is_s3_backend(settings):
        _project_paths(settings, project_id)
        with fence(settings.state_dir, "project:" + project_id.casefold()):
            recover_for_transition(settings, project_id)
            return _transition_legacy(settings, project_id, target_tier, keep_renders_in_cold=keep_renders_in_cold)
    if project_id.casefold() == "v2":
        raise ValueError("Slug reservado para o namespace de storage v2")
    with _managed_s3_client(settings, s3_client) as client:
        return _transition_tier_s3(settings, project_id, target_tier, keep_renders_in_cold=keep_renders_in_cold, client=client)


def _transition_tier_s3(settings: Settings, project_id: str, target_tier: TierState, *, keep_renders_in_cold: bool, client: Any) -> dict[str, Any]:
    from .drive_catalog import recover_for_transition

    paths = _project_paths(settings, project_id)
    storage = StorageV2(settings, client)
    with fence(settings.state_dir, "project:" + project_id.casefold()), fence(settings.state_dir, "cas"):
        recover_for_transition(settings, project_id)
        storage.recover_workspaces()
        storage.reconcile(project_id)
        before = project_storage_status(settings, project_id, s3_client=client)
        origin = before["tier"]
        if origin == target_tier:
            return {"changed": False, "reason": f"Projeto já está em {origin}", **before}
        records = storage.catalog.active(project_id)
        if origin == "HOT":
            integrity = storage.archive_hot(project_id, target_tier, keep_renders_in_cold)
        elif before.get("storage_format") == "v2":
            if target_tier == "HOT":
                integrity = storage.restore(records[0])
            else:
                integrity = storage.archive_remote(project_id, target_tier, keep_renders_in_cold, record=records[0])
        elif target_tier == "HOT":
            with fence(settings.state_dir, "dependencies", timeout=5.0):
                result = _transition_legacy(settings, project_id, target_tier, s3_client=client)
            return {**result, "provenance": "legacy", "original_inputs_attested": False}
        else:
            legacy = _locate_project(settings, project_id, s3_client=client)
            if legacy is None or legacy[2] != "s3":
                raise ValueError("Restaure a cópia local legada para HOT antes de arquivar em v2")
            integrity = storage.archive_remote(project_id, target_tier, keep_renders_in_cold, legacy_tier=origin)
        after = project_storage_status(settings, project_id, s3_client=client)
        return {
            "changed": True, "from_tier": origin, "to_tier": target_tier,
            "before_mb": before["total_mb"], "saved_mb": round(max(0, before["total_mb"] - after["total_mb"]), 2),
            "integrity": integrity, "provenance": "v2", **after,
        }


def verify_hydrate_inputs(
    settings: Settings,
    project_id: str,
    *,
    s3_client: Any | None = None,
) -> dict[str, Any]:
    use_s3 = _is_s3_backend(settings)
    with ExitStack() as stack:
        client = stack.enter_context(_managed_s3_client(settings, s3_client)) if use_s3 else None
        return _verify_hydrate_inputs_impl(settings, project_id, use_s3=use_s3, client=client)


def _verify_hydrate_inputs_impl(settings: Settings, project_id: str, *, use_s3: bool, client: Any | None) -> dict[str, Any]:
    if use_s3 and not _project_paths(settings, project_id)["hot"].exists():
        storage = StorageV2(settings, client)
        if records := storage.catalog.active(project_id):
            manifest = storage.manifest(records[0])
            count = sum(e["type"] == "file" and e["path"].startswith("inbox/") for e in manifest["entries"])
            return {"project_id": project_id, "tier": records[0]["tier"], "manifest_found": True,
                    "expected_count": count, "matched_count": count, "missing": [], "mismatched": [],
                    "ready_to_hydrate": records[0]["tier"] == "WARM", "provenance": "v2"}
    loc = _locate_project(settings, project_id, s3_client=client)
    if loc is None:
        raise FileNotFoundError(f"Projeto não encontrado: {project_id}")
    tier, root, kind = loc

    manifest_key = f"{project_id}/recipe/inbox_manifest.json"
    expected: list[dict[str, Any]] | None = None
    if kind == "s3":
        assert client is not None
        bucket = _s3_bucket_for_tier(settings, tier)
        try:
            obj = client.get_object(Bucket=bucket, Key=manifest_key)
            expected = json.loads(obj["Body"].read().decode("utf-8")).get("files", [])
        except Exception as exc:
            err_code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
            if err_code in ("NoSuchKey", "404", "NotFound") or isinstance(exc, FileNotFoundError):
                expected = None
            else:
                raise
    elif root is not None:
        manifest_path = root / "recipe" / "inbox_manifest.json"
        if manifest_path.is_file():
            expected = json.loads(manifest_path.read_text(encoding="utf-8")).get("files", [])

    if expected is None:
        return {"project_id": project_id, "tier": tier, "manifest_found": False, "ready": tier != "COLD"}

    inbox = (root / "inbox") if (kind == "local" and root is not None) else (_project_paths(settings, project_id)["hot"] / "inbox")
    matched: list[str] = []
    missing: list[dict[str, Any]] = []
    mismatched: list[dict[str, Any]] = []
    for item in expected:
        fp = inbox / item["rel_path"]
        if not fp.is_file():
            missing.append(item)
            continue
        got_sha = _sha256(fp)
        if got_sha != item["sha256"]:
            mismatched.append({**item, "got_sha256": got_sha})
        else:
            matched.append(item["rel_path"])

    return {
        "project_id": project_id,
        "tier": tier,
        "manifest_found": True,
        "expected_count": len(expected),
        "matched_count": len(matched),
        "missing": missing,
        "mismatched": mismatched,
        "ready_to_hydrate": len(missing) == 0 and len(mismatched) == 0,
    }


def _append_purge_audit(settings: Settings, payload: dict[str, Any]) -> None:
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    with (settings.state_dir / "purge_audit.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
        fh.flush()


def _purge_legacy(
    settings: Settings,
    project_id: str,
    *,
    confirm: bool,
    confirm_slug: str,
    s3_client: Any | None = None,
) -> dict[str, Any]:
    if not confirm or confirm_slug != project_id:
        raise PermissionError("PURGE_TOTAL exige confirm=True e confirm_slug exatamente igual ao project_id")

    use_s3 = _is_s3_backend(settings)
    with ExitStack() as stack:
        client = stack.enter_context(_managed_s3_client(settings, s3_client)) if use_s3 else None
        return _purge_legacy_impl(settings, project_id, confirm=confirm, confirm_slug=confirm_slug, use_s3=use_s3, client=client)


def _purge_legacy_impl(
    settings: Settings,
    project_id: str,
    *,
    confirm: bool,
    confirm_slug: str,
    use_s3: bool,
    client: Any | None,
) -> dict[str, Any]:
    loc = _locate_project(settings, project_id, s3_client=client)
    if loc is None:
        raise FileNotFoundError(f"Projeto não encontrado: {project_id}")
    tier, root, kind = loc

    if kind == "s3":
        assert client is not None
        bucket = _s3_bucket_for_tier(settings, tier)
        deleted_cnt, freed_b = _s3_delete_prefix_verified(client, bucket, project_id)
        freed_mb = round(freed_b / (1024 * 1024), 2)
        purged_path = f"s3://{bucket}/{project_id} ({deleted_cnt} objetos)"
        for extra_tier in ("WARM", "COLD"):
            b = _s3_bucket_for_tier(settings, extra_tier)  # type: ignore[arg-type]
            if b != bucket and _s3_prefix_exists(client, b, project_id):
                _s3_delete_prefix_verified(client, b, project_id)
    else:
        assert root is not None
        if use_s3 and client is not None:
            for extra_tier in ("WARM", "COLD"):
                b = _s3_bucket_for_tier(settings, extra_tier)  # type: ignore[arg-type]
                if _s3_prefix_exists(client, b, project_id):
                    _s3_delete_prefix_verified(client, b, project_id)
        freed_mb = round(_dir_size_bytes(root) / (1024 * 1024), 2)
        shutil.rmtree(root)
        purged_path = str(root)

    audit = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "action": "PURGE_TOTAL",
        "project_id": project_id,
        "tier": tier,
        "backend": "s3" if kind == "s3" else "local-ssd",
        "freed_mb": freed_mb,
        "path": purged_path,
    }
    _append_purge_audit(settings, audit)
    return audit


def purge_total(settings: Settings, project_id: str, *, confirm: bool, confirm_slug: str, s3_client=None):
    from botocore.exceptions import BotoCoreError, ClientError
    from .drive_catalog import forget_project

    if not confirm or confirm_slug != project_id:
        raise PermissionError("PURGE_TOTAL exige confirm=True e confirm_slug exatamente igual ao project_id")
    paths = _project_paths(settings, project_id)
    if not _is_s3_backend(settings):
        with fence(settings.state_dir, "project:" + project_id.casefold()):
            result = _purge_legacy(settings, project_id, confirm=confirm, confirm_slug=confirm_slug)
            forget_project(settings, project_id)
            return result
    if project_id.casefold() == "v2":
        raise ValueError("Slug reservado para o namespace de storage v2")
    with _managed_s3_client(settings, s3_client, catalog_only=True) as client:
        return _purge_total_s3(settings, project_id, confirm=confirm, confirm_slug=confirm_slug, client=client)


def _purge_total_s3(settings: Settings, project_id: str, *, confirm: bool, confirm_slug: str, client: Any) -> dict[str, Any]:
    from botocore.exceptions import BotoCoreError, ClientError
    from .drive_catalog import forget_project

    paths = _project_paths(settings, project_id)
    storage = StorageV2(settings, client)
    with fence(settings.state_dir, "project:" + project_id.casefold()), fence(settings.state_dir, "cas"):
        storage.recover_workspaces()
        hot_dir = paths["hot"]
        if not storage.catalog.rows(project_id):
            if hot_dir.exists():
                with fence(settings.state_dir, "dependencies", timeout=5.0):
                    assert_no_inbox_dependents(settings, project_id)
                    freed_mb = round(_dir_size_bytes(hot_dir) / (1024 * 1024), 2)
                    staged = settings.m8_studio_data / ".staging" / f"purge-{project_id}-{uuid.uuid4().hex[:8]}"
                    staged.parent.mkdir(parents=True, exist_ok=True)
                    hot_dir.rename(staged)

                s3_warning = None
                try:
                    for extra_tier in ("WARM", "COLD"):
                        b = _s3_bucket_for_tier(settings, extra_tier)  # type: ignore[arg-type]
                        if _s3_prefix_exists(client, b, project_id):
                            _s3_delete_prefix_verified(client, b, project_id)
                except (BotoCoreError, ClientError, OSError, RuntimeError):
                    s3_warning = (
                        "Catálogo S3 indisponível; apenas a cópia HOT local foi removida. "
                        "Verifique eventuais resquícios legados em WARM/COLD quando o S3 voltar."
                    )

                shutil.rmtree(staged)
                forget_project(settings, project_id)
                audit: dict[str, Any] = {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "action": "PURGE_TOTAL",
                    "project_id": project_id,
                    "tier": "HOT",
                    "backend": "local-ssd",
                    "freed_mb": freed_mb,
                    "path": str(hot_dir),
                }
                if s3_warning is not None:
                    audit.update(degraded=True, s3_cleanup_skipped=True, storage_warning=s3_warning)
                _append_purge_audit(settings, audit)
                return audit

            try:
                result = _purge_legacy(settings, project_id, confirm=confirm, confirm_slug=confirm_slug, s3_client=client)
            except (BotoCoreError, ClientError, OSError) as exc:
                raise StorageUnavailable("Storage S3 indisponível para localizar ou purgar projeto remoto.") from exc
            forget_project(settings, project_id)
            return result

        try:
            legacy = _locate_project(settings, project_id, s3_client=client)
            status = project_storage_status(settings, project_id, s3_client=client) if (
                legacy or storage.catalog.active(project_id)
            ) else None
            _s3_prefix_exists(client, settings.s3_bucket_warm.strip(), project_id)
            _s3_prefix_exists(client, settings.s3_bucket_cold.strip(), project_id)
        except (BotoCoreError, ClientError, OSError) as exc:
            raise StorageUnavailable(
                "Storage S3 indisponível para purgar gerações remotas. Nenhum dado local foi removido."
            ) from exc

        staged_v2: Path | None = None
        with fence(settings.state_dir, "dependencies", timeout=5.0):
            assert_no_inbox_dependents(settings, project_id)
            if hot_dir.exists():
                staged_v2 = settings.m8_studio_data / ".staging" / f"purge-{project_id}-{uuid.uuid4().hex[:8]}"
                staged_v2.parent.mkdir(parents=True, exist_ok=True)
                hot_dir.rename(staged_v2)

        audit = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "action": "PURGE_TOTAL",
            "project_id": project_id,
            "tier": status["tier"] if status else None,
            "backend": "s3",
            "path": status["path"] if status else "v2",
            "freed_mb": None,
            "cas_physical_deleted": 0,
        }
        _append_purge_audit(settings, {**audit, "phase": "intent"})
        try:
            storage.purge(project_id)
            for bucket in (settings.s3_bucket_warm, settings.s3_bucket_cold):
                _s3_delete_prefix_verified(client, bucket, project_id)
        except (BotoCoreError, ClientError, OSError) as exc:
            if staged_v2 is not None and staged_v2.exists() and not hot_dir.exists():
                staged_v2.rename(hot_dir)
            raise StorageUnavailable(
                "Storage S3 indisponível para purgar gerações remotas. Nenhum dado local foi removido."
            ) from exc
        except BaseException:
            if staged_v2 is not None and staged_v2.exists() and not hot_dir.exists():
                staged_v2.rename(hot_dir)
            raise

        if staged_v2 is not None and staged_v2.exists():
            shutil.rmtree(staged_v2)
        elif legacy and legacy[2] == "local" and legacy[1] is not None and legacy[1].exists():
            shutil.rmtree(legacy[1])
        forget_project(settings, project_id)
        _append_purge_audit(settings, {**audit, "phase": "completed"})
        return audit
