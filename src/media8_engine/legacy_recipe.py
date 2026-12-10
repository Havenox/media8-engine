"""Preserva a composição já aprovada ao importar uma receita anterior ao Plano 008."""

from hashlib import sha256
from pathlib import Path

from . import edit_presets as library
from .gsap_asset import localize_legacy


def fingerprint(project):
    tracked = {}
    recipe = project / "recipe"
    for pattern in (
        "*words*.json",
        "*palavras*.json",
        "face_layout.json",
        "cut_timeline.json",
        "brand-kit.json",
        "overrides.json",
        "feedback_log.jsonl",
    ):
        for path in recipe.glob(pattern):
            tracked[path.name] = sha256(path.read_bytes()).hexdigest()
    return tracked


def approved_output(project: Path, spec: dict):
    recipe = project / "recipe"
    manifest = recipe / "legacy-approved.json"
    old_spec = recipe / "project.spec.json"
    if manifest.exists():
        record = library.read(manifest)
    elif (
        not (recipe / "resolved-config.json").exists()
        and old_spec.is_file()
        and (project / "hf/index.html").is_file()
    ):
        record = {
            "spec": library.read(old_spec),
            "inputs": fingerprint(project),
            "files": {},
        }
        for pattern in ("index.html", "*.json", "compositions/cenas/*.html"):
            for path in (project / "hf").glob(pattern):
                relative = path.relative_to(project / "hf").as_posix()
                content = path.read_bytes()
                digest = sha256(content).hexdigest()
                storage = recipe / "legacy-approved" / digest
                storage.parent.mkdir(parents=True, exist_ok=True)
                if not storage.exists():
                    storage.write_bytes(content)
                record["files"][relative] = digest
        library.write(manifest, record)
    else:
        return None
    if record["spec"] == spec and record["inputs"] == fingerprint(project):
        return record
    return None


def preserve_output(project: Path, record):
    locked = {
        f"compositions/cenas/{scene['id']}.html"
        for scene in record["spec"].get("scenes", [])
        if scene.get("locked")
    }
    for relative, digest in record["files"].items():
        dest = library.asset(project / "hf", relative)
        if dest.exists() and relative in locked:
            continue
        source = library.asset(project / "recipe/legacy-approved", digest)
        data = source.read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError("Hash inválido na composição legada: " + relative)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(localize_legacy(data) if relative == "index.html" else data)
