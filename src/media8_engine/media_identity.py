"""Project-local identity of committed media. Callers serialize updates per project."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

INDEX_PATH = "recipe/media_identity.json"


def sha256_file(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def load(project: Path) -> list[dict]:
    try:
        document = json.loads((project / INDEX_PATH).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if document.get("schema_version") != 1 or not isinstance(document.get("records"), list):
        raise ValueError("Versão ou formato inválido de media_identity.json")
    return document["records"]


def save(project: Path, records: list[dict]) -> None:
    index = project / INDEX_PATH
    index.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=index.parent, prefix=".media_identity.", delete=False) as stage:
        temporary = Path(stage.name)
        try:
            stage.write((json.dumps({"schema_version": 1, "records": records}, ensure_ascii=False, indent=2)
                         + "\n").encode("utf-8"))
            stage.close()
            temporary.replace(index)
        finally:
            stage.close()
            temporary.unlink(missing_ok=True)


def locate(project: Path, records: list[dict], role: str, sha: str, size: int, accepts=lambda record: True) -> dict | None:
    for record in records:
        if (record["role"], record["original_sha256"], record["original_size"], record["status"]) != (
            role, sha, size, "committed"
        ):
            continue
        if not accepts(record):
            continue
        stored = (project / record["stored_path"]).resolve()
        if project not in stored.parents:
            continue
        try:
            if stored.is_file() and stored.stat().st_size == record["stored_size"]:
                if sha256_file(stored) == record["stored_sha256"]:
                    return record
        except FileNotFoundError:
            continue
    return None


def commit(records: list[dict], path: str, role: str, sha: str, size: int, origin: str, **fields) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    records[:] = [record for record in records if record["stored_path"] != path]
    record = {
        "original_sha256": sha, "original_size": size,
        "stored_sha256": sha, "stored_size": size, "stored_path": path,
        "role": role, "original_name": Path(path).name, "aliases": [],
        "action": "pass_through", "origin": origin, "status": "committed",
        "created_at": now, "updated_at": now,
        **fields,
    }
    records.append(record)
    return record


def add_alias(record: dict, path: str) -> bool:
    if path == record["stored_path"] or path in record["aliases"]:
        return False
    record["aliases"].append(path)
    record["updated_at"] = datetime.now(timezone.utc).isoformat()
    return True
