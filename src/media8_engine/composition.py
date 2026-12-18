"""Identidade da entrada de render, independente das saídas e evidências."""

import hashlib
import json
from pathlib import Path

_ACTIVE_RECIPE = {
    "project.spec.json", "spec.json", "resolved-config.json", "library-lock.json",
    "cut_timeline.json", "palavras_onda.json", "events.json", "inputs-manifest.json",
    "motion-instances.json",
}
_IGNORED_DIRS = {
    "node_modules", "renders", "render", "tmp", "temp", "__pycache__", ".cache",
    "cache", ".git", ".hyperframes",
}


def composition_hash(root: Path) -> str:
    paths = set()
    for path in (root / "hf").rglob("*"):
        relative = path.relative_to(root)
        if (
            not set(relative.parts[1:-1]).intersection(_IGNORED_DIRS)
            and not path.name.startswith(".")
            and not path.name.endswith((".part", ".tmp", ".legenda-tmp", "~", ".log"))
            and path.is_file()
        ):
            paths.add(relative)
    paths.update(
        Path("recipe", name) for name in _ACTIVE_RECIPE if (root / "recipe" / name).is_file()
    )
    resolved = root / "recipe/resolved-config.json"
    if resolved.is_file():
        config = json.loads(resolved.read_text(encoding="utf-8"))
        for field in ("inputs_manifest", "events"):
            name = config.get(field)
            if isinstance(name, str) and name == Path(name).name and name.endswith(".json"):
                relative = Path("recipe", name)
                if (root / relative).is_file():
                    paths.add(relative)
    manifest = []
    for relative in sorted(paths, key=Path.as_posix):
        with (root / relative).open("rb") as source:
            manifest.append((relative.as_posix(), hashlib.file_digest(source, "sha256").hexdigest()))
    return hashlib.sha256(json.dumps(manifest, separators=(",", ":")).encode()).hexdigest()
