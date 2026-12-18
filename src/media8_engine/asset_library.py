"""Biblioteca central versionada de assets puros (dados imutáveis) e lock aditivo."""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import stat
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import portalocker
from pydantic import Field

from .config import Settings
from .edit_presets import read, write
from .editorial_schema import Closed, ID, Version, asset, check
from .ref_profiles import sha
from .skill_registry import link, regular

AssetType = Literal[
    "character_25d",
    "model_3d",
    "character_3d",
    "font",
    "logo",
    "image",
    "audio",
]

ALLOWED_EXT = frozenset(
    {
        ".svg",
        ".glb",
        ".json",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".woff2",
        ".ttf",
        ".otf",
        ".ogg",
        ".opus",
        ".flac",
        ".wav",
        ".mp4",
        ".webm",
        ".md",
    }
)
BLOCKED_EXT = frozenset(
    {
        ".js",
        ".mjs",
        ".cjs",
        ".html",
        ".htm",
        ".css",
        ".py",
        ".ps1",
        ".sh",
        ".bat",
        ".exe",
        ".dll",
    }
)
_PROMOTE_ROOTS = ("hf", "inbox", "derived", "recipe")
_SVG_UNSAFE_RE = re.compile(
    r"<\s*script\b|javascript\s*:|\bon[a-z]+\s*=",
    re.IGNORECASE,
)
LOCK_FILENAME = "library-lock.json"


class AssetFile(Closed):
    path: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size_bytes: int = Field(ge=0)


class AssetManifest(Closed):
    schema_version: Literal[1] = 1
    id: ID
    version: Version
    type: AssetType
    name: str = Field(min_length=1)
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    entrypoint: str = Field(min_length=1)
    preview: str | None = None
    files: list[AssetFile] = Field(min_length=1)
    capabilities: list[str] = Field(default_factory=list)
    defaults: dict[str, Any] = Field(default_factory=dict)
    origin: dict[str, Any] = Field(default_factory=dict)
    snapshot_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


def library_assets_root(cfg: Settings) -> Path:
    return cfg.library_dir / "assets"


def _semver_key(version: str) -> tuple[int, int, int]:
    check(Version, version, "/version")
    major, minor, patch = version.split(".")
    return int(major), int(minor), int(patch)


def _validate_rel_file(rel: str) -> str:
    clean = str(rel or "").strip().replace("\\", "/")
    if (
        not clean
        or clean.startswith("/")
        or ":" in clean
        or any(part in ("", ".", "..") for part in clean.split("/"))
    ):
        raise ValueError(f"Caminho relativo inválido: {rel!r}")
    if any(part.startswith(".") for part in clean.split("/")):
        raise ValueError(f"Arquivos ou diretórios ocultos não são permitidos: {rel!r}")
    if clean == "manifest.json":
        raise ValueError("manifest.json é gerado pela Asset Library.")
    ext = Path(clean).suffix.lower()
    if ext in BLOCKED_EXT or ext not in ALLOWED_EXT:
        raise ValueError(
            "Extensão não permitida na Asset Library; código executável requer Skill Registry: "
            + clean
        )
    return clean


def _validate_svg_safety(path: Path) -> None:
    if path.suffix.lower() != ".svg":
        return
    body = path.read_text(encoding="utf-8", errors="replace")
    if _SVG_UNSAFE_RE.search(body):
        raise ValueError(f"SVG contém script ou handler inline não permitido: {path.name}")


def _asset_lock(cfg: Settings, asset_id: str, version: str):
    locks = library_assets_root(cfg) / ".locks"
    locks.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{asset_id}@{version}".encode("utf-8")).hexdigest()
    return portalocker.Lock(locks / f"{key}.lock", mode="ab", timeout=120)


def _snapshot_digest(file_entries: list[dict[str, Any]]) -> str:
    lines = "\n".join(
        f"{item['path']}:{item['sha256']}"
        for item in sorted(file_entries, key=lambda entry: entry["path"])
    )
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def parse_library_ref(raw: str) -> tuple[str, str | None, str | None]:
    """Interpreta `library:<id>[@<version>][/<sub_rel>]` ou `<id>@<version>`."""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("Referência de asset vazia")
    if text.startswith("library:"):
        text = text.removeprefix("library:")
    head, sep, sub_rel = text.partition("/")
    if sep:
        sub_rel = _validate_rel_file(sub_rel)
    else:
        sub_rel = None
    asset_id, has_ver, version = head.partition("@")
    check(ID, asset_id, "/id")
    if has_ver:
        check(Version, version, "/version")
    else:
        version = None
    return asset_id, version, sub_rel


def resolve_version(cfg: Settings, asset_id: str, version: str | None = None) -> str:
    check(ID, asset_id, "/id")
    base = library_assets_root(cfg) / asset_id
    if version is not None:
        check(Version, version, "/version")
        if not (base / version / "manifest.json").is_file():
            raise FileNotFoundError(f"Asset não encontrado: {asset_id}@{version}")
        return version
    if not base.is_dir():
        raise FileNotFoundError(f"Asset não encontrado: {asset_id}")
    candidates = [
        p.name
        for p in base.iterdir()
        if p.is_dir() and not p.name.startswith(".") and (p / "manifest.json").is_file()
    ]
    if not candidates:
        raise FileNotFoundError(f"Asset sem versões publicadas: {asset_id}")
    return max(candidates, key=_semver_key)


def get_manifest(
    cfg: Settings, asset_id: str, version: str | None = None
) -> tuple[Path, dict[str, Any]]:
    resolved = resolve_version(cfg, asset_id, version)
    root = regular(library_assets_root(cfg), f"{asset_id}/{resolved}")
    manifest_path = regular(root, "manifest.json")
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Asset não encontrado: {asset_id}@{resolved}")
    doc = check(AssetManifest, read(manifest_path)).model_dump()
    return root, doc


def resolve_asset_file(
    cfg: Settings, asset_id: str, version: str | None, rel_path: str
) -> Path:
    root, doc = get_manifest(cfg, asset_id, version)
    clean = _validate_rel_file(rel_path)
    allowed = {entry["path"] for entry in doc["files"]}
    if clean not in allowed:
        raise FileNotFoundError(f"Arquivo ausente do manifesto: {clean}")
    target = regular(root, clean)
    if not target.is_file():
        raise FileNotFoundError(f"Arquivo ausente em disco: {clean}")
    return target


def list_assets(
    cfg: Settings,
    *,
    asset_type: str | None = None,
    tag: str | None = None,
    q: str | None = None,
    latest_only: bool = True,
) -> list[dict[str, Any]]:
    root = library_assets_root(cfg)
    if not root.is_dir():
        return []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for manifest_path in sorted(root.glob("*/*/manifest.json")):
        if manifest_path.parent.name.startswith(".") or manifest_path.parent.parent.name.startswith("."):
            continue
        doc = check(AssetManifest, read(manifest_path)).model_dump()
        if asset_type and doc["type"] != asset_type:
            continue
        if tag and tag.casefold() not in {t.casefold() for t in doc.get("tags", [])}:
            continue
        if q:
            needle = q.casefold()
            hay = " ".join(
                [doc["id"], doc["name"], doc.get("description", ""), *doc.get("tags", [])]
            ).casefold()
            if needle not in hay:
                continue
        grouped.setdefault(doc["id"], []).append(doc)

    items: list[dict[str, Any]] = []
    for asset_id in sorted(grouped):
        versions = sorted(grouped[asset_id], key=lambda item: _semver_key(item["version"]))
        selected = [versions[-1]] if latest_only else versions
        for doc in selected:
            items.append(
                {
                    "id": doc["id"],
                    "version": doc["version"],
                    "ref": f"{doc['id']}@{doc['version']}",
                    "type": doc["type"],
                    "name": doc["name"],
                    "description": doc["description"],
                    "tags": doc["tags"],
                    "entrypoint": doc["entrypoint"],
                    "preview": doc["preview"],
                    "capabilities": doc["capabilities"],
                    "snapshot_sha256": doc["snapshot_sha256"],
                    "files_count": len(doc["files"]),
                }
            )
    return items


def _collect_staged_files(staged_dir: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for directory, dirs, names in os.walk(staged_dir, followlinks=False):
        for entry_name in [*dirs, *names]:
            p = Path(directory) / entry_name
            if link(p):
                raise ValueError(f"Symlink ou junction não permitido: {entry_name}")
        for fname in names:
            p = Path(directory) / fname
            if not p.is_file():
                raise ValueError(f"Arquivo especial não permitido: {fname}")
            rel = p.relative_to(staged_dir).as_posix()
            clean = _validate_rel_file(rel)
            _validate_svg_safety(p)
            entries.append(
                {
                    "path": clean,
                    "sha256": sha(p),
                    "size_bytes": p.stat().st_size,
                }
            )
    if not entries:
        raise ValueError("Pacote de asset sem arquivos válidos")
    return sorted(entries, key=lambda item: item["path"])


def _publish_from_staged(
    cfg: Settings,
    metadata: dict[str, Any],
    staged_dir: Path,
    *,
    mode: str,
    project_id: str | None = None,
) -> dict[str, Any]:
    asset_id = check(ID, metadata.get("id"), "/id")
    version = check(Version, metadata.get("version"), "/version")
    asset_type = check(AssetType, metadata.get("type"), "/type")
    name = check(str, metadata.get("name") or asset_id, "/name").strip()
    if not name:
        raise ValueError("/name: obrigatório")
    description = str(metadata.get("description") or "")
    tags = [str(t).strip() for t in metadata.get("tags", []) if str(t).strip()]
    capabilities = [str(c).strip() for c in metadata.get("capabilities", []) if str(c).strip()]
    defaults = metadata.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ValueError("/defaults: objeto obrigatório")

    files = _collect_staged_files(staged_dir)
    file_paths = {item["path"] for item in files}
    raw_entrypoint = metadata.get("entrypoint")
    if raw_entrypoint is None:
        if len(files) == 1:
            raw_entrypoint = files[0]["path"]
        else:
            raise ValueError("/entrypoint: obrigatório quando há múltiplos arquivos")
    entrypoint = _validate_rel_file(str(raw_entrypoint))
    if entrypoint not in file_paths:
        raise ValueError(f"entrypoint ausente dos arquivos enviados: {entrypoint}")

    preview = metadata.get("preview")
    if preview is not None:
        preview = _validate_rel_file(str(preview))
        if preview not in file_paths:
            raise ValueError(f"preview ausente dos arquivos enviados: {preview}")

    snapshot = _snapshot_digest(files)
    origin = {
        **(metadata.get("origin") or {}),
        "mode": mode,
        **({"project_id": project_id} if project_id else {}),
        "published_at": datetime.now(UTC).isoformat(),
    }
    manifest_doc = check(
        AssetManifest,
        {
            "schema_version": 1,
            "id": asset_id,
            "version": version,
            "type": asset_type,
            "name": name,
            "description": description,
            "tags": tags,
            "entrypoint": entrypoint,
            "preview": preview,
            "files": files,
            "capabilities": capabilities,
            "defaults": defaults,
            "origin": origin,
            "snapshot_sha256": snapshot,
        },
    ).model_dump()

    root = library_assets_root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    with _asset_lock(cfg, asset_id, version):
        dest = regular(root, f"{asset_id}/{version}")
        existing_manifest = dest / "manifest.json"
        if existing_manifest.is_file():
            existing = check(AssetManifest, read(existing_manifest)).model_dump()
            if existing["snapshot_sha256"] != snapshot:
                raise FileExistsError(
                    f"Colisão de versão imutável: {asset_id}@{version} já existe com outro conteúdo"
                )
            return {
                **existing,
                "ref": f"{asset_id}@{version}",
                "already_published": True,
            }
        if dest.exists():
            raise FileExistsError(f"Destino ocupado em {asset_id}@{version}")

        dest.parent.mkdir(parents=True, exist_ok=True)
        write(staged_dir / "manifest.json", manifest_doc)
        staged_dir.rename(dest)
        return {
            **manifest_doc,
            "ref": f"{asset_id}@{version}",
            "already_published": False,
        }


def publish_from_archive(
    cfg: Settings, metadata: dict[str, Any], archive_bytes: bytes
) -> dict[str, Any]:
    max_bytes = cfg.library_asset_max_upload_mb * 1024 * 1024
    if len(archive_bytes) > max_bytes:
        raise ValueError(
            f"Archive excede limite configurado de {cfg.library_asset_max_upload_mb} MB"
        )
    root = library_assets_root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix=".stage-zip-") as temp:
        staged = Path(temp) / "pkg"
        staged.mkdir()
        total = 0
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            for entry in zf.infolist():
                if entry.is_dir():
                    continue
                if stat.S_ISLNK(entry.external_attr >> 16):
                    raise ValueError(f"Symlink não permitido no archive: {entry.filename}")
                total += entry.file_size
                if total > max_bytes:
                    raise ValueError(
                        f"Conteúdo descompactado excede {cfg.library_asset_max_upload_mb} MB"
                    )
                clean = _validate_rel_file(entry.filename)
                dest = regular(staged, clean)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(entry) as src, dest.open("xb") as out:
                    shutil.copyfileobj(src, out)
        return _publish_from_staged(cfg, metadata, staged, mode="upload")


def promote_from_project(
    cfg: Settings,
    project_id: str,
    metadata: dict[str, Any],
    files_map: list[dict[str, str]],
) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", project_id or ""):
        raise ValueError("project_id inválido")
    proj = (cfg.projects_dir / project_id).resolve()
    if not proj.is_dir():
        raise FileNotFoundError(f"Projeto não encontrado em HOT: {project_id}")
    if not files_map:
        raise ValueError("files_map obrigatório para promoção")

    root = library_assets_root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix=".stage-promote-") as temp:
        staged = Path(temp) / "pkg"
        staged.mkdir()
        for item in files_map:
            src_rel = str(item.get("source_rel") or "").strip().replace("\\", "/")
            if not src_rel or Path(src_rel).parts[0] not in _PROMOTE_ROOTS:
                raise ValueError(f"source_rel fora das pastas permitidas do projeto: {src_rel!r}")
            src = asset(proj, src_rel)
            if link(src) or not src.is_file():
                raise FileNotFoundError(f"Arquivo de origem ausente no projeto: {src_rel}")
            tgt_rel = _validate_rel_file(item.get("target_rel") or Path(src_rel).name)
            dest = regular(staged, tgt_rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        return _publish_from_staged(
            cfg, metadata, staged, mode="promote", project_id=project_id
        )


def materialize_asset(cfg: Settings, hf_dir: Path, ref: str) -> dict[str, Any]:
    asset_id, req_ver, sub_rel = parse_library_ref(ref)
    src_root, doc = get_manifest(cfg, asset_id, req_ver)
    version = doc["version"]
    rel_base = f"assets/library/{asset_id}/{version}"
    target = regular(hf_dir, rel_base)

    def verify(directory: Path) -> None:
        for entry in doc["files"]:
            out = regular(directory, entry["path"])
            if not out.is_file() or sha(out) != entry["sha256"]:
                raise ValueError(
                    f"Falha de integridade ao materializar {asset_id}@{version}: {entry['path']}"
                )

    if target.exists():
        verify(target)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            stage = Path(temp) / "asset"
            stage.mkdir()
            for entry in doc["files"]:
                src = regular(src_root, entry["path"])
                dst = regular(stage, entry["path"])
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
            verify(stage)
            stage.rename(target)

    selected = sub_rel or doc["entrypoint"]
    if selected not in {entry["path"] for entry in doc["files"]}:
        raise ValueError(f"Arquivo {selected!r} ausente em {asset_id}@{version}")

    return {
        "ref": f"{asset_id}@{version}",
        "id": asset_id,
        "version": version,
        "type": doc["type"],
        "snapshot_sha256": doc["snapshot_sha256"],
        "root_rel": rel_base,
        "entrypoint_rel": f"{rel_base}/{doc['entrypoint']}",
        "selected_rel": f"{rel_base}/{selected}",
        "preview_rel": f"{rel_base}/{doc['preview']}" if doc.get("preview") else None,
        "defaults": doc.get("defaults", {}),
        "capabilities": doc.get("capabilities", []),
        "files": [entry["path"] for entry in doc["files"]],
    }


def read_library_lock(recipe_dir: Path) -> dict[str, Any] | None:
    lock_path = recipe_dir / LOCK_FILENAME
    if not lock_path.is_file():
        return None
    return read(lock_path)


def write_library_lock(
    recipe_dir: Path, revision: int, lock_data: dict[str, Any]
) -> None:
    payload = {
        "schema_version": 1,
        "revision": revision,
        "library_assets": lock_data.get("library_assets", {}),
        "overlay_profiles": lock_data.get("overlay_profiles", []),
        "overlay_defaults": lock_data.get("overlay_defaults", {}),
    }
    write(recipe_dir / LOCK_FILENAME, payload)
    write(recipe_dir / f"library-lock-r{revision}.json", payload)
