"""Lossless project trees, signed manifests and bounded tar/Zstd streams."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import stat
import tarfile
import unicodedata
from collections import Counter
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote

import zstandard


class StorageIntegrityError(RuntimeError):
    """The source or an archive could not be verified."""


SHA256 = re.compile(r"[0-9a-f]{64}\Z")
GENERATION = re.compile(r"[0-9a-f]{32}\Z")
COMPRESSED = frozenset(".mp4 .mov .mkv .webm .jpg .jpeg .webp .aac .mp3 .m4a .opus .avif .flac .gif".split())
LOSSLESS = frozenset(".wav .png .bmp .tif .tiff".split())
DOC = frozenset(".json .html .css .js .mjs .txt .edl .xml .yaml .yml .md".split())
LIMIT = 1024 * 1024


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def signed(payload: dict, key: bytes, key_id: str) -> bytes:
    document = {**payload, "key_id": key_id}
    return canonical({**document, "signature": hmac.digest(key, canonical(document), "sha256").hex()})


def authenticate(raw: bytes, key: bytes, key_id: str) -> dict:
    try:
        document = json.loads(raw)
        signature = document.pop("signature")
        if document["key_id"] != key_id or not hmac.compare_digest(signature, hmac.digest(key, canonical(document), "sha256").hex()):
            raise ValueError("signature")
        if raw != canonical({**document, "signature": signature}):
            raise ValueError("canonical")
    except (ValueError, KeyError, AttributeError, TypeError, UnicodeError) as exc:
        raise StorageIntegrityError("Manifesto de storage com assinatura ou representação inválida") from exc
    return document


def path_key(path: str) -> str:
    if not isinstance(path, str) or not path:
        raise StorageIntegrityError("Caminho de storage ausente")
    for component in path.split("/"):
        if (
            component in ("", ".", "..") or component.endswith((" ", ".")) or
            re.search(r'[\x00-\x1f<>:"\\|?*]', component) or
            PureWindowsPath(component).is_reserved()
        ):
            raise StorageIntegrityError(f"Caminho não portável: {path!r}")
    return unicodedata.normalize("NFC", path).casefold()


def sha_file(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _metadata(path: Path) -> tuple[os.stat_result, dict]:
    info = path.lstat()
    if (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0) or
        not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)) or
        stat.S_ISREG(info.st_mode) and info.st_nlink != 1
    ):
        raise StorageIntegrityError(f"Tipo de entrada não suportado: {path.name}")
    if hasattr(os, "listxattr") and os.listxattr(path, follow_symlinks=False):
        raise StorageIntegrityError(f"Atributos estendidos não suportados: {path.name}")
    if os.name == "nt":
        _reject_windows_streams(path)
    return info, {"mode": stat.S_IMODE(info.st_mode), "mtime_ns": info.st_mtime_ns}


def _reject_windows_streams(path: Path) -> None:
    import ctypes
    from ctypes import wintypes

    class Stream(ctypes.Structure):
        _fields_ = [("size", ctypes.c_int64), ("name", wintypes.WCHAR * 296)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.FindFirstStreamW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.FindFirstStreamW.restype = wintypes.HANDLE
    kernel.FindNextStreamW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel.FindClose.argtypes = [wintypes.HANDLE]
    stream = Stream()
    handle = kernel.FindFirstStreamW(str(path), 0, ctypes.byref(stream), 0)
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error == 38:  # ERROR_HANDLE_EOF: no streams
            return
        raise ctypes.WinError(error)
    try:
        while True:
            if stream.name != "::$DATA":
                raise StorageIntegrityError(f"Stream alternativo não suportado: {path.name}")
            if not kernel.FindNextStreamW(handle, ctypes.byref(stream)):
                error = ctypes.get_last_error()
                if error != 38:
                    raise ctypes.WinError(error)
                break
    finally:
        kernel.FindClose(handle)


def inventory(root: Path) -> dict:
    root_stat, root_meta = _metadata(root)
    if not stat.S_ISDIR(root_stat.st_mode):
        raise StorageIntegrityError("Raiz do projeto não é um diretório")
    entries = []
    paths = set()

    def walk(folder: Path) -> None:
        for child in sorted(folder.iterdir(), key=lambda entry: entry.name):
            path = child.relative_to(root).as_posix()
            key = path_key(path)
            if key in paths:
                raise StorageIntegrityError(f"Colisão de caminhos: {path}")
            paths.add(key)
            info, meta = _metadata(child)
            if stat.S_ISDIR(info.st_mode):
                entries.append({"path": path, "type": "directory", **meta})
                walk(child)
            else:
                digest = sha_file(child)
                now = child.lstat()
                if (info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode) != (
                    now.st_ino, now.st_size, now.st_mtime_ns, now.st_mode
                ):
                    raise StorageIntegrityError(f"Arquivo mudou durante inventário: {path}")
                entries.append({"path": path, "type": "file", "size": info.st_size, "sha256": digest, **meta})

    walk(root)
    return {"root": root_meta, "entries": sorted(entries, key=lambda e: e["path"])}


def partition(tree: dict, *, cold: bool, known_blobs: set[str]) -> list[dict]:
    counts = Counter(e["sha256"] for e in tree["entries"] if e["type"] == "file")
    selected = []
    for entry in tree["entries"]:
        if entry["type"] == "directory":
            selected.append(entry)
            continue
        ext = Path(entry["path"]).suffix.lower()
        digest = entry["sha256"]
        blob = not cold and entry["size"] >= LIMIT and (
            ext in COMPRESSED or ext in LOSSLESS and (counts[digest] > 1 or digest in known_blobs)
        )
        selected.append({**entry, "storage": "blob" if blob else "bundle"})
    return selected


def cold_tree(tree: dict, keep_renders: bool) -> dict:
    roots = ("recipe", "renders", "hf/renders") if keep_renders else ("recipe",)
    return {**tree, "entries": [e for e in tree["entries"] if
        (keep_renders and e["path"] == "hf" and e["type"] == "directory") or
        any(e["path"] == root or e["path"].startswith(root + "/") for root in roots)]}


def verify_schema(manifest: dict) -> None:
    seen = {}
    try:
        root = manifest["root"]
        if not (type(root["mode"]) is int and 0 <= root["mode"] <= 0o777 and type(root["mtime_ns"]) is int):
            raise ValueError("root")
        for entry in manifest["entries"]:
            name = entry["path"]
            key = path_key(name)
            if key in seen or type(entry["mtime_ns"]) is not int or type(entry["mode"]) is not int or not 0 <= entry["mode"] <= 0o777:
                raise ValueError(name)
            seen[key] = entry
            if entry["type"] == "directory":
                continue
            allowed = ("bundle",) if manifest["tier"] == "COLD" else ("bundle", "blob")
            if (entry["type"] != "file" or entry["storage"] not in allowed or
                    type(entry["size"]) is not int or entry["size"] < 0 or not SHA256.fullmatch(entry["sha256"])):
                raise ValueError(name)
        for entry in seen.values():
            name = entry["path"]
            if "/" in name:
                parent = seen.get(path_key(name.rsplit("/", 1)[0]))
                if parent is None or parent["type"] != "directory" or parent["path"] != name.rsplit("/", 1)[0]:
                    raise ValueError(name)
        bundle = manifest["bundle"]
        if type(bundle["size"]) is not int or bundle["size"] < 0 or not all(
            SHA256.fullmatch(bundle[key]) for key in ("sha256", "tar_sha256")
        ):
            raise ValueError("bundle")
    except (KeyError, TypeError, ValueError) as exc:
        raise StorageIntegrityError("Estrutura do manifesto de storage inválida") from exc


class _DigestStream:
    def __init__(self, file):
        self.file = file
        self.digest = hashlib.sha256()

    def write(self, block):
        self.digest.update(block)
        return self.file.write(block)

    def read(self, size):
        block = self.file.read(size)
        self.digest.update(block)
        return block


def write_bundle(source: Path, output: Path, entries: list[dict]) -> dict:
    with output.open("wb") as raw, zstandard.ZstdCompressor(level=3).stream_writer(raw, closefd=False) as compressed:
        stream = _DigestStream(compressed)
        with tarfile.open(fileobj=stream, mode="w|", format=tarfile.PAX_FORMAT) as tar:
            for entry in entries:
                if entry.get("storage") != "bundle":
                    continue
                member = tarfile.TarInfo(entry["path"])
                member.size = entry["size"]
                member.mode = entry["mode"]
                with (source / entry["path"]).open("rb") as file:
                    hashed = _DigestStream(file)
                    tar.addfile(member, hashed)
                    if hashed.digest.hexdigest() != entry["sha256"]:
                        raise StorageIntegrityError(f"Arquivo mudou durante empacotamento: {entry['path']}")
    return {"size": output.stat().st_size, "sha256": sha_file(output), "tar_sha256": stream.digest.hexdigest()}


def extract_bundle(archive: Path, target: Path, manifest: dict, selected: set[str]) -> None:
    expected = {e["path"]: e for e in manifest["entries"] if e.get("storage") == "bundle"}
    with archive.open("rb") as raw, zstandard.ZstdDecompressor().stream_reader(raw) as expanded:
        stream = _DigestStream(expanded)
        with tarfile.open(fileobj=stream, mode="r|") as tar:
            for member in tar:
                entry = expected.pop(member.name, None)
                if entry is None or not member.isfile() or member.size != entry["size"]:
                    raise StorageIntegrityError(f"Entrada inesperada no bundle: {member.name!r}")
                if member.name in selected:
                    with tar.extractfile(member) as file, (target / member.name).open("xb") as dest:
                        shutil.copyfileobj(file, dest, LIMIT)
        while stream.read(LIMIT):
            pass
    if expected or stream.digest.hexdigest() != manifest["bundle"]["tar_sha256"]:
        raise StorageIntegrityError("SHA-256 do tar ou inventário de membros divergente")


def timestamp_precision(path: Path) -> int:
    """Only the Windows DrvFS/9p mount loses subsecond precision on writes."""
    mountinfo = Path("/proc/self/mountinfo")
    if not mountinfo.is_file():
        return 1
    target = path.resolve()
    best = Path("/")
    precision = 1
    for line in mountinfo.read_text().splitlines():
        header, _, details = line.partition(" - ")
        mount = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), header.split()[4]))
        if (mount != target and mount not in target.parents) or len(mount.parts) < len(best.parts):
            continue
        filesystem, _, options = details.split(maxsplit=2)
        best = mount
        precision = 1_000_000_000 if filesystem == "9p" and "aname=drvfs;" in options else 1
    return precision


def normalize_mtimes(tree: dict, precision_ns: int) -> dict:
    if precision_ns == 1:
        return tree
    def normalized(entry):
        return {**entry, "mtime_ns": entry["mtime_ns"] // precision_ns * precision_ns}
    return {"root": normalized(tree["root"]), "entries": [normalized(e) for e in tree["entries"]]}


def apply_metadata(root: Path, tree: dict) -> None:
    for entry in sorted(tree["entries"], key=lambda e: e["path"].count("/"), reverse=True):
        path = root / entry["path"]
        os.chmod(path, entry["mode"])
        value = entry["mtime_ns"]
        os.utime(path, ns=(value, value))
    os.chmod(root, tree["root"]["mode"])
    value = tree["root"]["mtime_ns"]
    os.utime(root, ns=(value, value))


def expected_tree(manifest: dict) -> dict:
    return {"root": manifest["root"], "entries": [{k: v for k, v in e.items() if k != "storage"} for e in manifest["entries"]]}


def _strings(obj, key=""):
    if isinstance(obj, dict):
        for field, value in obj.items():
            yield from _strings(value, field)
    elif isinstance(obj, list):
        for value in obj:
            yield from _strings(value, key)
    elif isinstance(obj, str):
        yield key, obj


def dependencies(root: Path, entries, *, slug=None) -> dict:
    links, profiles = set(), set()
    references = re.compile(r"(?:^|[/\s'\"])(?:projects/|\.{2}/)([a-zA-Z0-9_][a-zA-Z0-9_.-]*)/inbox(?=/|[\s'\"]|$)", re.I)
    for entry in entries:
        path = entry["path"]
        if path == "recipe/source_links.json" or path.startswith(("recipe/docs/", "recipe/imports/")):
            continue
        if entry["type"] != "file" or Path(path).suffix.lower() not in DOC:
            continue
        content = (root / path).read_bytes().decode("utf-8", errors="replace")
        values = [(None, content)]
        if path.lower().endswith(".json"):
            try:
                values.extend(_strings(json.loads(content.lstrip("\ufeff"))))
            except ValueError:
                pass
        for field, value in values:
            normal = unquote(value.replace("\\", "/").replace("//", "/"))
            links.update((path, match.group(1)) for match in references.finditer(normal)
                         if match.group(1).casefold() != (slug or root.name).casefold())
            if field in ("brand_kit", "edit_preset", "ref_profile"):
                profiles.add((path, field, value))
    return {"inbox_projects": [{"from": p, "slug": s} for p, s in sorted(links)],
            "profiles": [{"from": p, "kind": k, "id": v} for p, k, v in sorted(profiles)]}
