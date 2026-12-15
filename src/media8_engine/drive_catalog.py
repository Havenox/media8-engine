"""Project catalog and recoverable publication for Google Drive imports."""

import hashlib
import json
import os
import stat
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import media_identity, transfer
from .drive_api import DriveError
from .storage_format import path_key
from .storage_guard import mutation

CATALOG = "recipe/source_links.json"
DOC_LIMIT = 50 * 1024**2
DOC_TOTAL = 250 * 1024**2
RECIPE_LIMIT = 5 * 1024**2
ACTIVE = {"queued", "downloading", "verifying", "normalizing", "publishing"}


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_json(path: Path, default):
    try:
        with path.open(encoding="utf-8") as source:
            return json.load(source)
    except FileNotFoundError:
        return default


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".drive-", delete=False) as output:
        candidate = Path(output.name)
        try:
            output.write((json.dumps(value, ensure_ascii=True, indent=2) + "\n").encode())
            output.flush()
            os.fsync(output.fileno())
            output.close()
            candidate.replace(path)
        finally:
            output.close()
            candidate.unlink(missing_ok=True)


def project_path(settings, project_id: str) -> Path:
    if not project_id or len(project_id) > 128 or any(c in project_id for c in ("/", "\\", ":", "..")):
        raise DriveError("drive_project_invalid", 400)
    transfer.sanitize_filename(project_id)
    projects = settings.projects_dir.resolve()
    path = projects / project_id
    if not path.is_dir():
        from .storage_manager import project_storage_status

        try:
            project_storage_status(settings, project_id)
        except FileNotFoundError:
            raise DriveError("drive_project_not_found", 404) from None
        raise DriveError("drive_project_not_hot", 409)
    if path.resolve() != path:
        raise DriveError("drive_path_conflict", 409)
    return path


def incarnation(project: Path) -> list[int]:
    info = project.stat()
    return [info.st_dev, info.st_ino]


def checked_path(project: Path, relative: str) -> Path:
    path_key(relative)
    parent = project
    if parent.resolve() != parent or not parent.is_dir():
        raise DriveError("drive_project_changed", 409)
    for segment in relative.split("/"):
        if parent.is_dir():
            try:
                match = next((p for p in parent.iterdir()
                              if unicodedata.normalize("NFC", p.name).casefold() == segment.casefold()), None)
            except (OSError, ValueError):
                raise DriveError("drive_path_conflict", 409) from None
            if match is not None and match.name != segment:
                raise DriveError("drive_path_conflict", 409)
        parent = parent / segment
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise DriveError("drive_path_conflict", 409)
    if project not in parent.resolve().parents:
        raise DriveError("drive_path_conflict", 409)
    return parent


def file_fingerprint(path: Path) -> tuple[int, int, int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def verified_file(project: Path, receipt: dict):
    try:
        path = checked_path(project, receipt["stored_path"])
        before = file_fingerprint(path)
        if before[2] == receipt["stored_size"] and media_identity.sha256_file(path) == receipt["stored_sha256"]:
            if file_fingerprint(path) == before:
                return path, before
    except (OSError, DriveError, KeyError):
        pass
    return None


class Catalog:
    def __init__(self, settings, project: Path):
        self.settings = settings
        self.project = project
        self.project_id = project.name
        self.generation = incarnation(project)
        self.state = state_path(settings, self.project_id)

    def validate(self) -> None:
        try:
            if self.project.resolve() != self.project or incarnation(self.project) != self.generation:
                raise FileNotFoundError
        except OSError:
            raise DriveError("drive_project_changed", 409) from None

    @contextmanager
    def update(self):
        with mutation(self.settings, self.project_id, hold_dependencies=False):
            self.validate()
            with self.lock():
                yield

    def lock(self):
        return transfer._named_lock(self.settings, "drive:" + self.project_id.casefold())

    def load(self) -> dict:
        catalog = read_json(checked_path(self.project, CATALOG), {
            "schema_version": 1, "catalog_revision": 0, "sources": [], "nodes": [],
            "ingestions": [], "operations": {},
        })
        if not isinstance(catalog, dict) or catalog.get("schema_version") != 1:
            raise DriveError("drive_catalog_invalid", 409)
        return catalog

    def save(self, document: dict) -> None:
        document["catalog_revision"] += 1
        write_json(checked_path(self.project, CATALOG), document)

    def keys(self) -> dict:
        return read_json(self.state / "resource_keys.json", {})

    def save_keys(self, keys: dict) -> None:
        if keys:
            write_json(self.state / "resource_keys.json", keys)

    def update_items(self, items: list[dict]) -> None:
        by_id = {item["ingestion_id"]: item for item in items}
        with self.lock():
            document = self.load()
            for item in document["ingestions"]:
                if item["ingestion_id"] in by_id:
                    item.update(by_id[item["ingestion_id"]])
            self.save(document)

    def pending_intents(self):
        return (self.state / "commits").glob("*.json")

    def reconcile(self) -> None:
        if any(self.pending_intents()):
            with mutation(self.settings, self.project_id, hold_dependencies=False), transfer._identity_lock(self.settings, self.project):
                self.recover_locked()

    def recover_locked(self) -> None:
        """Run while holding the project fence and excluding other index writers."""
        self.validate()
        for intent in sorted(self.pending_intents()):
            pending = read_json(intent, None)
            if pending is None:
                continue
            entry, record = pending["item"], pending["record"]
            receipt = pending["receipt"]
            records = media_identity.load(self.project)
            previous = next((row for row in records if row["stored_path"] == receipt["stored_path"]), None)
            compatible = previous is None or previous["stored_sha256"] == receipt["stored_sha256"]
            if pending["incarnation"] == self.generation and compatible and verified_file(self.project, receipt):
                if previous is None or previous.get("provenance") == record.get("provenance"):
                    records = [row for row in records if row["stored_path"] != record["stored_path"]]
                    media_identity.save(self.project, [*records, record])
                entry = {**entry, **receipt, "status": "ingested", "updated_at": timestamp(), "error": None}
            else:
                entry = {**entry, "status": "failed", "updated_at": timestamp(),
                         "error": {"code": "drive_commit_interrupted", "retryable": True}}
            self.update_items([entry])
            intent.unlink(missing_ok=True)


class Publication:
    def __init__(self, catalog: Catalog, entry: dict, destination: Path, phase, checkpoint):
        self.catalog = catalog
        self.entry = entry
        self.destination = destination
        self.phase = phase
        self.checkpoint = checkpoint
        self.intent = catalog.state / "commits" / (entry["ingestion_id"] + ".json")

    def validate(self) -> None:
        self.catalog.validate()
        self.validate_target(self.destination)

    def validate_target(self, path: Path) -> None:
        if checked_path(self.catalog.project, path.relative_to(self.catalog.project).as_posix()) != path:
            raise DriveError("drive_path_conflict", 409)

    def prepare(self, record: dict, receipt: dict) -> None:
        # Called under the transfer identity lock. Concurrent Drive publications cannot
        # pass the aggregate DOC cap using the same pre-publication byte count.
        path = checked_path(self.catalog.project, record["stored_path"])
        if record["role"] == "doc":
            root = self.catalog.project / "recipe" / "docs"
            used = 0
            for directory, subdirs, files in os.walk(root, followlinks=False):
                base = Path(directory)
                for name in [*subdirs, *files]:
                    member = checked_path(self.catalog.project, (base / name).relative_to(self.catalog.project).as_posix())
                    if member.is_file() and member != path:
                        used += member.stat().st_size
            if used + receipt["stored_size"] > DOC_TOTAL:
                raise DriveError("doc_retention_limit", 413)
        # Retaining the intent makes a crash after rename recoverable without a
        # second copy of the payload.
        write_json(self.intent, {"incarnation": self.catalog.generation, "item": self.entry,
                                 "record": record, "receipt": receipt})

    def finish(self, receipt: dict) -> None:
        self.entry.update(receipt, status="ingested", updated_at=timestamp(), error=None)
        self.catalog.update_items([self.entry])
        self.intent.unlink(missing_ok=True)


def recover_for_transition(settings, project_id: str) -> None:
    project = settings.projects_dir.resolve() / project_id
    if project.is_dir():
        catalog = Catalog(settings, project)
        if any(catalog.pending_intents()):
            with transfer._identity_lock(settings, project):
                catalog.recover_locked()


def state_path(settings, project_id: str) -> Path:
    key = hashlib.sha256(project_id.casefold().encode()).hexdigest()
    return settings.state_dir / "drive" / key


def forget_project(settings, project_id: str) -> None:
    """Called under the exclusive project fence after existing purge checks."""
    directory = state_path(settings, project_id)
    if directory.is_dir():
        import shutil

        shutil.rmtree(directory)
