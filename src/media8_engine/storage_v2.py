"""Immutable S3 generations and content-addressed WARM blobs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from botocore.exceptions import ClientError

from . import storage_format as fmt
from .storage_catalog import Catalog
from .storage_guard import StorageConflict, fence


_ABSENT = {"404", "NoSuchKey", "NotFound"}
_BLOB_PREFIX = "v2/blobs/sha256/"
_MANIFEST_LIMIT = 64 * 1024 * 1024


def blob_key(digest: str) -> str:
    if not fmt.SHA256.fullmatch(digest):
        raise fmt.StorageIntegrityError("SHA-256 de blob inválido")
    return f"{_BLOB_PREFIX}{digest[:2]}/{digest[2:4]}/{digest}"


def prefix(slug: str, generation: str, tier: str) -> str:
    fmt.path_key(slug)
    if not fmt.GENERATION.fullmatch(generation) or "/" in slug or tier not in ("WARM", "COLD"):
        raise fmt.StorageIntegrityError("Identidade de geração inválida")
    return f"v2/{'projects' if tier == 'WARM' else 'cold'}/{slug}/{generation}/"


def _body(client, bucket, key):
    try:
        return client.get_object(Bucket=bucket, Key=key)["Body"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in _ABSENT:
            raise FileNotFoundError(key) from exc
        raise


def _json_bytes(client, bucket, key) -> bytes:
    with closing(_body(client, bucket, key)) as body:
        payload = body.read(_MANIFEST_LIMIT + 1)
    if len(payload) > _MANIFEST_LIMIT:
        raise fmt.StorageIntegrityError("Manifesto excede o limite de leitura")
    return payload


def verify_bytes(client, bucket, key, expected_size, expected_hash, destination=None):
    digest = hashlib.sha256()
    length = 0
    with closing(_body(client, bucket, key)) as body:
        while block := body.read(fmt.LIMIT):
            length += len(block)
            if length > expected_size:
                raise fmt.StorageIntegrityError(f"Tamanho remoto divergente: {key}")
            digest.update(block)
            if destination is not None:
                destination.write(block)
    if length != expected_size or digest.hexdigest() != expected_hash:
        raise fmt.StorageIntegrityError(f"SHA-256 ou tamanho do corpo remoto divergente: {key}")


def _put_immutable(client, bucket, key, path, size, digest):
    try:
        verify_bytes(client, bucket, key, size, digest)
    except FileNotFoundError:
        from .storage_manager import _s3_transfer_config

        client.upload_file(str(path), bucket, key, ExtraArgs={"Metadata": {"sha256": digest}},
                           Config=_s3_transfer_config())
        verify_bytes(client, bucket, key, size, digest)
        return True
    return False


def _fingerprint(tree):
    return hashlib.sha256(fmt.canonical(tree)).hexdigest()


def _file_write(path: Path, payload: bytes):
    with path.open("wb") as file:
        file.write(payload)


def _list(client, bucket, path):
    from .storage_manager import _s3_list_objects

    return _s3_list_objects(client, bucket, path)


def _delete_exclusive(client, bucket, path):
    objects = _list(client, bucket, path)
    for start in range(0, len(objects), 1000):
        response = client.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": obj["Key"]} for obj in objects[start:start + 1000]], "Quiet": False},
        )
        if response.get("Errors"):
            raise fmt.StorageIntegrityError("Falha na remoção de objetos exclusivos de uma geração")
    if _list(client, bucket, path):
        raise fmt.StorageIntegrityError("Objetos exclusivos de uma geração ainda existem")


def assert_no_inbox_dependents(settings, slug):
    """Call under the exclusive dependencies fence immediately before removal."""
    target = slug.casefold()
    slug_bytes = target.encode("utf-8")
    projects = [
        project for project in sorted(settings.projects_dir.iterdir())
        if project.is_dir() and project.name.casefold() != target and not project.name.startswith(".")
    ]
    if not projects:
        return

    def scan_project(project: Path) -> str | None:
        def propagate(error):
            raise error

        for folder, dirs, files in os.walk(project, followlinks=False, onerror=propagate):
            if Path(folder) == project / "hf":
                # Producer runtime caches are not authored dependencies.
                dirs[:] = [d for d in dirs if d not in (".hyperframes", ".transcode-cache")]
            for name in files:
                item = Path(folder) / name
                if item.suffix.lower() not in fmt.DOC:
                    continue
                rel = item.relative_to(project).as_posix()
                if rel == "recipe/source_links.json" or rel.startswith(("recipe/docs/", "recipe/imports/")):
                    continue
                raw = item.read_bytes()
                lower = raw.lower()
                if b"inbox" not in lower:
                    continue
                if slug_bytes not in lower and b"%" not in raw:
                    continue
                links = fmt.dependencies(project, [{"path": rel, "type": "file"}], slug=project.name)["inbox_projects"]
                if any(ref["slug"].casefold() == target for ref in links):
                    return project.name
        return None

    if len(projects) == 1:
        hit = scan_project(projects[0])
        dependents = [hit] if hit else []
    else:
        with ThreadPoolExecutor(max_workers=min(8, len(projects))) as pool:
            dependents = sorted(name for name in pool.map(scan_project, projects) if name)
    if dependents:
        raise StorageConflict("Inbox referenciado por projetos HOT: " + ", ".join(dependents))


class StorageV2:
    def __init__(self, settings, client):
        self.settings = settings
        self.client = client
        self.catalog = Catalog(settings.state_dir)
        self.key_id = settings.warm_cas_key_id

    def bucket(self, tier):
        return self.settings.s3_bucket_warm.strip() if tier == "WARM" else self.settings.s3_bucket_cold.strip()

    def signing_key(self, *, create=False):
        if self.settings.warm_cas_hmac_key:
            key = self.settings.warm_cas_hmac_key.encode("utf-8")
        else:
            path = self.settings.state_dir / "storage-v2-hmac.key"
            if create and not path.exists():
                # Only a fenced writer can create a key, before the first publication.
                pending = path.with_suffix(".tmp")
                fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as file:
                    file.write(secrets.token_bytes(32))
                    file.flush()
                    os.fsync(file.fileno())
                pending.replace(path)
            try:
                key = path.read_bytes()
            except FileNotFoundError as exc:
                raise fmt.StorageIntegrityError("Chave HMAC de storage v2 indisponível") from exc
        if not self.key_id or len(key) < 32:
            raise fmt.StorageIntegrityError("Identidade ou chave HMAC de storage v2 inválida")
        return key

    @staticmethod
    def cold_archive_name(tier):
        return "cold.tar.zst" if tier == "COLD" else "bundle.tar.zst"

    def _stage(self):
        directory = self.settings.m8_studio_data / ".staging"
        directory.mkdir(parents=True, exist_ok=True)
        return TemporaryDirectory(prefix="storage-v2-", dir=directory)

    def recover_workspaces(self):
        """The global CAS fence guarantees no active writer owns these stages."""
        staging = self.settings.m8_studio_data / ".staging"
        if not staging.is_dir():
            return
        for path in staging.iterdir():
            if re.fullmatch(r"storage-v2-[a-zA-Z0-9_-]+", path.name):
                shutil.rmtree(path)

    def _verify_identity(self, record, document):
        if (
            document.get("schema_version") != 2 or document.get("reader_version") != 2 or
            document.get("slug") != record["slug"] or document.get("generation_id") != record["snapshot_id"] or
            document.get("tier") != record["tier"]
        ):
            raise fmt.StorageIntegrityError("Identidade assinada da geração divergente")

    def manifest(self, record):
        bucket = self.bucket(record["tier"])
        root = prefix(record["slug"], record["snapshot_id"], record["tier"])
        key = self.signing_key()
        commit = fmt.authenticate(_json_bytes(self.client, bucket, root + "commit.json"), key, self.key_id)
        self._verify_identity(record, commit)
        if commit.get("kind") != "commit":
            raise fmt.StorageIntegrityError("Marcador de commit inválido")
        raw = _json_bytes(self.client, bucket, root + "manifest.json")
        digest = hashlib.sha256(raw).hexdigest()
        if commit.get("manifest_sha256") != digest or (
            record["manifest_sha"] is not None and record["manifest_sha"] != digest
        ):
            raise fmt.StorageIntegrityError("Manifesto não corresponde ao commit ou catálogo")
        manifest = fmt.authenticate(raw, key, self.key_id)
        self._verify_identity(record, manifest)
        fmt.verify_schema(manifest)
        return manifest

    def _known_blobs(self):
        return {obj["Key"].rsplit("/", 1)[-1] for obj in _list(self.client, self.bucket("WARM"), _BLOB_PREFIX)}

    def _snapshot(self, slug, tier, source, complete, workspace, *, source_hash=None, source_id=None, legacy_tier=None):
        generation = uuid.uuid4().hex
        root = prefix(slug, generation, tier)
        bucket = self.bucket(tier)
        known = (self._known_blobs() | self.catalog.known_lossless(slug)) if tier == "WARM" else set()
        entries = fmt.partition(complete, cold=tier == "COLD", known_blobs=known)
        archive_name = self.cold_archive_name(tier)
        archive = workspace / archive_name
        bundle = fmt.write_bundle(source, archive, entries)
        key = self.signing_key(create=True)
        identity = {"schema_version": 2, "reader_version": 2, "slug": slug, "generation_id": generation, "tier": tier}
        payload = {**identity, "root": complete["root"], "entries": entries, "bundle": bundle,
                   "dependencies": fmt.dependencies(source, entries, slug=slug)}
        raw = fmt.signed(payload, key, self.key_id)
        fmt.verify_schema(payload)
        if len(raw) > _MANIFEST_LIMIT:
            raise fmt.StorageIntegrityError("Manifesto excede o limite de leitura")
        sha = hashlib.sha256(raw).hexdigest()
        blobs = {entry["sha256"]: entry for entry in entries if entry.get("storage") == "blob"}
        lossless = {e["sha256"] for e in entries if e["type"] == "file" and e["size"] >= fmt.LIMIT
                    and Path(e["path"]).suffix.lower() in fmt.LOSSLESS} if tier == "WARM" else set()
        self.catalog.pending(slug, generation, tier, source_hash, source_id, legacy_tier, sha, blobs, lossless, time.time())
        new_blobs = 0
        new_blob_bytes = 0
        for digest, entry in blobs.items():
            size = entry["size"]
            if _put_immutable(self.client, self.bucket("WARM"), blob_key(digest), source / entry["path"], size, digest):
                new_blobs += 1
                new_blob_bytes += size
        _put_immutable(self.client, bucket, root + archive_name, archive, bundle["size"], bundle["sha256"])
        manifest = workspace / "manifest.json"
        _file_write(manifest, raw)
        _put_immutable(self.client, bucket, root + "manifest.json", manifest, len(raw), sha)
        fmt.authenticate(_json_bytes(self.client, bucket, root + "manifest.json"), key, self.key_id)
        if source_hash is not None and _fingerprint(fmt.inventory(source)) != source_hash:
            raise StorageConflict("Projeto HOT mudou antes do commit de storage")
        record = next(r for r in self.catalog.rows(slug) if r["snapshot_id"] == generation)
        marker = workspace / "commit.json"
        marker_data = fmt.signed({**identity, "kind": "commit", "manifest_sha256": sha}, key, self.key_id)
        _file_write(marker, marker_data)
        _put_immutable(self.client, bucket, root + "commit.json", marker, len(marker_data), hashlib.sha256(marker_data).hexdigest())
        self.manifest(record)
        self._commit(record)
        self._finish(record)
        if tier == "COLD":
            self._clean_released(slug)
        return {"generation_id": generation, "new_blobs": new_blobs, "new_blob_bytes": new_blob_bytes,
                "new_objects": new_blobs + 3, "uploaded_bytes": new_blob_bytes + bundle["size"] + len(raw) + len(marker_data),
                "verification": "get_sha256", "files_verified": sum(e["type"] == "file" for e in entries)}

    def _commit(self, record):
        if record["tier"] == "COLD":
            # Publishing COLD can release previous WARM roots for this slug.
            with fence(self.settings.state_dir, "dependencies", timeout=5.0):
                assert_no_inbox_dependents(self.settings, record["slug"])
                self.catalog.commit(record)
        else:
            self.catalog.commit(record)

    def _finish(self, record):
        slug = record["slug"]
        if record["cleanup_hot"]:
            source = self.settings.projects_dir / slug
            removal = self.settings.m8_studio_data / ".staging" / ("remove-" + record["snapshot_id"])
            with fence(self.settings.state_dir, "dependencies", timeout=5.0):
                if source.exists():
                    if removal.exists():
                        raise StorageConflict("Origem HOT e staging de remoção coexistem")
                    assert_no_inbox_dependents(self.settings, slug)
                    if _fingerprint(fmt.inventory(source)) != record["source_hash"]:
                        self.catalog.cleanup_finished(record["snapshot_id"])
                        raise StorageConflict("Projeto HOT mudou depois do commit e foi preservado")
                    removal.parent.mkdir(parents=True, exist_ok=True)
                    source.rename(removal)
                if removal.exists() and not record["delete_verified"]:
                    try:
                        if _fingerprint(fmt.inventory(removal)) != record["source_hash"]:
                            raise StorageConflict("Projeto HOT mudou durante a publicação e foi preservado")
                        self.catalog.authorize_cleanup(record["snapshot_id"])
                    except BaseException:
                        if not source.exists():
                            removal.rename(source)
                        raise
                if removal.exists():
                    shutil.rmtree(removal)
        if record["cleanup_legacy_tier"]:
            from .storage_manager import _s3_delete_prefix_verified

            _s3_delete_prefix_verified(self.client, self.bucket(record["cleanup_legacy_tier"]), slug)
        self.catalog.cleanup_finished(record["snapshot_id"])

    def reconcile(self, slug):
        for record in self.catalog.rows(slug):
            tier = record["tier"]
            generation = record["snapshot_id"]
            if record["state"] == "released":
                continue
            if record["state"] == "pending":
                try:
                    manifest = self.manifest(record)
                except FileNotFoundError:
                    location = prefix(slug, generation, tier)
                    # A published marker with missing data is ambiguous, not an abandoned upload.
                    try:
                        _json_bytes(self.client, self.bucket(tier), location + "commit.json")
                    except FileNotFoundError:
                        _delete_exclusive(self.client, self.bucket(tier), location)
                        self.catalog.release([generation])
                        continue
                    raise fmt.StorageIntegrityError("Commit publicado está incompleto")
                with self._stage() as directory:
                    self.materialize(record, Path(directory) / "verify", manifest=manifest)
                self._commit(record)
            if record["cleanup_hot"] or record["cleanup_legacy_tier"]:
                self._finish(record)
        self._clean_released(slug)

    def archive_hot(self, slug, target, keep_renders):
        source = self.settings.projects_dir / slug
        tree = fmt.inventory(source)
        initial = _fingerprint(tree)
        with fence(self.settings.state_dir, "dependencies", timeout=5.0):
            assert_no_inbox_dependents(self.settings, slug)
        selected = fmt.cold_tree(tree, keep_renders) if target == "COLD" else tree
        with self._stage() as directory:
            workspace = Path(directory)
            probe = workspace / "mtime-probe"
            value = 1700000000123456700
            precision = fmt.timestamp_precision(workspace)
            expected = value // precision * precision
            probe.touch()
            os.utime(probe, ns=(expected, expected))
            if probe.stat().st_mtime_ns != expected:
                raise fmt.StorageIntegrityError("Volume não restaura os timestamps na precisão publicada")
            return self._snapshot(slug, target, source, selected, workspace, source_hash=initial)

    def materialize(self, record, target, *, manifest=None, recipe_only=False, cold_only=False, keep_renders=True):
        manifest = manifest if manifest is not None else self.manifest(record)
        tree = fmt.expected_tree(manifest)
        if recipe_only or cold_only:
            tree = fmt.cold_tree(tree, keep_renders and not recipe_only)
        selected = {entry["path"] for entry in tree["entries"]}
        target.mkdir()
        for entry in tree["entries"]:
            if entry["type"] == "directory":
                (target / entry["path"]).mkdir(parents=True, exist_ok=True)
        bucket = self.bucket(record["tier"])
        location = prefix(record["slug"], record["snapshot_id"], record["tier"])
        archive = target.with_name(target.name + ".tar.zst")
        bundle = manifest["bundle"]
        with archive.open("xb") as destination:
            verify_bytes(self.client, bucket, location + self.cold_archive_name(record["tier"]),
                         bundle["size"], bundle["sha256"], destination)
        fmt.extract_bundle(archive, target, manifest, selected)
        for entry in manifest["entries"]:
            if entry.get("storage") == "blob" and entry["path"] in selected:
                with (target / entry["path"]).open("xb") as output:
                    verify_bytes(self.client, self.bucket("WARM"), blob_key(entry["sha256"]),
                                 entry["size"], entry["sha256"], output)
        expected = fmt.normalize_mtimes(tree, fmt.timestamp_precision(target))
        fmt.apply_metadata(target, expected)
        if fmt.inventory(target) != expected:
            raise fmt.StorageIntegrityError("Árvore de restauração diverge do manifesto")
        return manifest

    def restore(self, record):
        hot = self.settings.projects_dir / record["slug"]
        with self._stage() as directory:
            path = Path(directory) / "restore"
            manifest = self.materialize(record, path)
            if hot.exists():
                raise FileExistsError(f"Destino HOT já existe: {record['slug']}")
            path.rename(hot)
        return {"generation_id": record["snapshot_id"], "manifest_verified": True,
                "files_verified": sum(e["type"] == "file" for e in manifest["entries"]),
                "mtime_precision_ns": fmt.timestamp_precision(hot),
                "rollback_generation_retained": True}

    def archive_remote(self, slug, target, keep_renders, *, record=None, legacy_tier=None):
        from .storage_manager import _s3_download_prefix_verified

        with self._stage() as directory:
            work = Path(directory)
            source = work / "source"
            if record:
                manifest = self.materialize(record, source, cold_only=target == "COLD", keep_renders=keep_renders)
                tree = fmt.expected_tree(manifest)
            else:
                allowed = ("recipe", "renders", "hf/renders") if keep_renders else ("recipe",)
                _s3_download_prefix_verified(self.client, self.bucket(legacy_tier), slug, source,
                                             only_subpaths=allowed if target == "COLD" else None, exact_subpaths=True)
                (source / "recipe" / "transfer_manifest.json").unlink(missing_ok=True)
                tree = fmt.inventory(source)
            if target == "COLD":
                tree = fmt.cold_tree(tree, keep_renders)
            return self._snapshot(slug, target, source, tree, work,
                                  source_id=record["snapshot_id"] if record else None, legacy_tier=legacy_tier)

    def purge(self, slug):
        records = self.catalog.rows(slug)
        for record in records:
            staged = self.settings.m8_studio_data / ".staging" / ("remove-" + record["snapshot_id"])
            if staged.exists():
                shutil.rmtree(staged)
        self.catalog.release([r["snapshot_id"] for r in records])

        self._clean_released(slug)

    def _clean_released(self, slug):
        for r in self.catalog.rows(slug):
            if r["state"] != "released":
                continue
            _delete_exclusive(self.client, self.bucket(r["tier"]), prefix(slug, r["snapshot_id"], r["tier"]))

    def live_blobs(self) -> set[str]:
        """Resolve all roots before making any change, including remote-only commits."""
        records = {record["snapshot_id"]: record for record in self.catalog.rows()}
        references = self.catalog.refs()
        live = set().union(*references.values())
        published = set()
        for tier, scope in (("WARM", "projects"), ("COLD", "cold")):
            groups = {}
            for obj in _list(self.client, self.bucket(tier), f"v2/{scope}/"):
                parts = obj["Key"].split("/")
                if len(parts) != 5 or not fmt.GENERATION.fullmatch(parts[3]):
                    raise fmt.StorageIntegrityError("Chave inesperada no namespace de gerações")
                slug, generation, leaf = parts[2:]
                groups.setdefault((slug, generation), set()).add(leaf)
            for (slug, generation), leaves in groups.items():
                archive = self.cold_archive_name(tier)
                full = {"commit.json", "manifest.json", archive}
                record = records.get(generation)
                if leaves - full or record and (record["slug"], record["tier"]) != (slug, tier):
                    raise fmt.StorageIntegrityError("Geração remota ambígua")
                if record and record["state"] == "released":
                    if leaves:
                        raise fmt.StorageIntegrityError("Geração liberada com limpeza exclusiva pendente")
                    continue
                if "commit.json" not in leaves and record and record["state"] == "pending":
                    continue
                if leaves != full:
                    raise fmt.StorageIntegrityError("Geração remota incompleta durante GC")
                manifest = self.manifest(record or {
                    "slug": slug, "tier": tier, "snapshot_id": generation, "manifest_sha": None,
                })
                digests = {entry["sha256"] for entry in manifest["entries"] if entry.get("storage") == "blob"}
                if record and digests != references.get(generation, set()):
                    raise fmt.StorageIntegrityError("Referências do catálogo divergem do manifesto assinado")
                published.add(generation)
                live.update(digests)
        if any(row["state"] == "committed" and gid not in published for gid, row in records.items()):
            raise fmt.StorageIntegrityError("Geração comprometida ausente no RustFS")
        return live

    def gc(self, *, dry_run=True, now=None):
        now = time.time() if now is None else now
        settings = self.settings
        with fence(settings.state_dir, "cas"), fence(settings.state_dir, "dependencies", timeout=5.0):
            live = self.live_blobs()
            bucket = self.bucket("WARM")
            objects = set()
            for obj in _list(self.client, bucket, _BLOB_PREFIX):
                digest = obj["Key"].rsplit("/", 1)[-1]
                if blob_key(digest) != obj["Key"]:
                    raise fmt.StorageIntegrityError("Chave divergente no namespace de blobs")
                objects.add(digest)
            with self.catalog.connect() as c:
                previous = {row["sha256"]: row for row in c.execute("SELECT * FROM cas_blobs")} if c else {}
            if any(digest in live for digest, row in previous.items() if row["deleting"]):
                raise fmt.StorageIntegrityError("Blob vivo está marcado para exclusão")
            orphans = objects - live
            due = {
                digest for digest in orphans if digest in previous and previous[digest]["quarantined_at"] is not None
                and now - previous[digest]["quarantined_at"] >= settings.warm_cas_gc_grace_days * 86400
            }
            unresolved = {digest for digest, row in previous.items() if row["deleting"]}
            candidates = (due | unresolved) - live
            result = {"dry_run": dry_run, "physical_delete_enabled": settings.warm_cas_gc_physical_delete_enabled,
                      "live": len(live), "quarantined": sorted(orphans), "eligible": sorted(candidates), "deleted": []}
            if dry_run:
                return result
            with self.catalog.connect(write=True) as c:
                for digest in live:
                    c.execute("UPDATE cas_blobs SET quarantined_at=NULL WHERE sha256=?", (digest,))
                for digest in orphans:
                    c.execute("""INSERT INTO cas_blobs(sha256,quarantined_at) VALUES(?,?)
                         ON CONFLICT(sha256) DO UPDATE SET quarantined_at=coalesce(quarantined_at,excluded.quarantined_at)""",
                              (digest, now))
            self._gc_audit({"event": "mark", **result})
            if not candidates or not settings.warm_cas_gc_physical_delete_enabled:
                return result
            # Never sweep on the same observation used to mark. A fresh full
            # remote/catalog reconciliation runs while the writer fence is held.
            if self.live_blobs() != live:
                raise fmt.StorageIntegrityError("Raízes mudaram entre mark e sweep")
            for digest in sorted(candidates):
                with self.catalog.connect(write=True) as c:
                    c.execute("UPDATE cas_blobs SET deleting=1 WHERE sha256=?", (digest,))
                self._gc_audit({"event": "delete_intent", "sha256": digest})
                key = blob_key(digest)
                response = self.client.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": key}], "Quiet": False})
                if response.get("Errors") or _list(self.client, bucket, key):
                    raise fmt.StorageIntegrityError("RustFS não confirmou a remoção de um blob CAS")
                with self.catalog.connect(write=True) as c:
                    c.execute("DELETE FROM cas_blobs WHERE sha256=?", (digest,))
                self._gc_audit({"event": "deleted", "sha256": digest})
                result["deleted"].append(digest)
            return result

    def _gc_audit(self, record):
        with (self.settings.state_dir / "storage_gc_audit.jsonl").open("a", encoding="utf-8") as log:
            log.write(json.dumps({"timestamp": time.time(), **record}, ensure_ascii=False) + "\n")
            log.flush()
            os.fsync(log.fileno())
