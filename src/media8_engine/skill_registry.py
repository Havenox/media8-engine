"""Registro administrativo de skills imutáveis e montagem dos arquivos offline."""

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Literal
from uuid import uuid4
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator
from pydantic import Field
from .editorial_schema import Closed, ID, Version, asset, check
from .edit_presets import read, write
from .ref_profiles import sha, flight
from . import clients

RenderProfile = Literal["dom-2d", "webgl-light", "webgl-heavy"]
RANK = {"dom-2d": 0, "webgl-light": 1, "webgl-heavy": 2}
CURATED = {
    "animation-principles",
    "motion-art-direction",
    "beat-sync-editing",
    "motion-broll",
    "explainer-high-energy",
    "animated-infographic",
    "apple-liquid-glass",
    "threejs-scene-motion",
    "character-presenter-25d",
}
EXCLUDED = {
    "object-separation",
    "sound-effects",
    "img2threejs",
    "liquid-glass-skill",
    "mockflow-apple-liquid-glass",
    "three.js-claude-skill-package",
    "motion-graphics-skill",
    "awesome-claude-video-skills",
}
VENDOR = {
    "three.core.js": "9edde002b066a9a05676a6127f67735b62baf399bdea529f2f7e31657da769e6",
    "three.module.js": "9052042d676cb0fdc1ddfefe193053f34b7ac0513a616fdac4535d49987812ea",
}
BANNED = re.compile(
    r"\b(?:Date\s*\.\s*now|performance\s*\.\s*now|THREE\s*\.\s*Clock|requestAnimationFrame|fetch|XMLHttpRequest|WebSocket|EventSource|eval|Function|Worker|SharedWorker|WebTransport|setInterval|setTimeout)\s*\(|(?:https?:)?//(?:cdn\.|unpkg\.|cdnjs\.|esm\.sh)|\bMath\.random\(",
    re.I,
)
CSP = "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self'; connect-src 'none'; worker-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"
CSP_META = '<meta http-equiv="Content-Security-Policy" content="' + CSP + '">'


class Origin(Closed):
    license: str = Field(min_length=1)
    author: str = Field(default=None)
    git: str = Field(default=None)
    commit: str = Field(default=None)
    subset: list[str] = Field(default_factory=list)


class RuntimeFile(Closed):
    path: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class Manifest(Closed):
    schema_version: Literal[1]
    id: ID
    version: Version
    summary: str = Field(min_length=1)
    tags: list[str]
    origin: Origin
    render_profile: RenderProfile
    host_scripts_policy: Literal["disabled"]
    instructions: Literal["SKILL.md"]
    bridge: Literal["m8-bridge.md"]
    runtime_files: list[RuntimeFile]
    references: list[str]
    examples: list[str] = Field(min_length=1, max_length=2)
    inputs_schema: dict


def link(path):
    s = path.lstat()
    return stat.S_ISLNK(s.st_mode) or bool(
        getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def regular(root, rel):
    path = asset(root, rel)
    for step in [
        root,
        *(
            root.joinpath(*Path(rel).parts[:i])
            for i in range(1, len(Path(rel).parts) + 1)
        ),
    ]:
        if (step.exists() or step.is_symlink()) and link(step):
            raise ValueError("Link ou junction não permitido: " + rel)
    return path


def inventory(root):
    if link(root):
        raise ValueError("Origem precisa ser diretório regular")
    files = {}
    for directory, dirs, names in os.walk(root, followlinks=False):
        for name in [*dirs, *names]:
            p = Path(directory) / name
            if link(p):
                raise ValueError("Link ou junction no pacote: " + name)
        for name in names:
            p = Path(directory) / name
            if not p.is_file():
                raise ValueError("Arquivo especial no pacote")
            files[p.relative_to(root).as_posix()] = sha(p)
    return files


def snapshot(files):
    return hashlib.sha256(
        "\n".join(k + ":" + files[k] for k in sorted(files)).encode()
    ).hexdigest()


def validate(root):
    files = inventory(root)
    raw = read(regular(root, "manifest.json"))
    manifest = check(Manifest, raw)
    if manifest.id in EXCLUDED or (
        manifest.origin.git and any(x in manifest.origin.git.lower() for x in EXCLUDED)
    ):
        raise ValueError("Origem ou pacote excluído da curadoria")
    if manifest.origin.git and not re.fullmatch(
        r"[a-f0-9]{40}", manifest.origin.commit or ""
    ):
        raise ValueError("Commit imutável obrigatório")
    for name in manifest.origin.subset:
        if any(
            piece
            in {
                "object-separation",
                "sound-effects",
                "remotion-video",
                "scripts",
                "after-effects",
                "manim",
            }
            for piece in Path(name).parts
        ):
            raise ValueError("Subconjunto excluído")
    if not (manifest.origin.git or manifest.origin.author):
        raise ValueError("Informe a origem e licença")
    if any(
        not regular(root, d).is_dir() for d in ("references", "runtime", "examples")
    ):
        raise ValueError("Estrutura do pacote incompleta")
    approved = {"manifest.json", "LICENSE", "SKILL.md", "m8-bridge.md"}
    for rel in manifest.references:
        if not rel.startswith("references/") or not rel.endswith(".md"):
            raise ValueError("Referência documental inválida")
        approved.add(rel)
    for rel in manifest.examples:
        if not rel.startswith("examples/") or not rel.endswith(".html"):
            raise ValueError("Exemplo HTML obrigatório")
        approved.add(rel)
    for file in manifest.runtime_files:
        rel = file.path
        if not rel.startswith("runtime/") or Path(rel).suffix.lower() not in {
            ".js",
            ".css",
            ".png",
            ".jpg",
            ".webp",
            ".woff2",
            ".svg",
            ".glsl",
            ".json",
        }:
            raise ValueError("Arquivo de runtime inválido: " + rel)
        if files.get(rel) != file.sha256:
            raise ValueError("Hash de runtime inválido: " + rel)
        approved.add(rel)
    if set(files) != approved:
        raise ValueError(
            "Arquivos ausentes ou fora do manifesto: " + str(set(files) ^ approved)
        )
    for rel in approved:
        path = regular(root, rel)
        if rel in manifest.examples or path.suffix in {".js", ".css", ".svg", ".glsl"}:
            if (
                VENDOR.get(path.name) == files[rel]
                and manifest.id == "threejs-scene-motion"
            ):
                continue
            body = path.read_text(encoding="utf-8")
            if BANNED.search(body) or re.search(
                r"(?:src|href)\s*=\s*['\"](?:https?:|//|file:)|url\(\s*['\"]?(?:https?:|//|file:)",
                body,
                re.I,
            ):
                raise ValueError(
                    "Runtime requer rede ou relógio fora do HyperFrames: " + rel
                )
    bridge = (root / "m8-bridge.md").read_text(encoding="utf-8").lower()
    for token in ("offline", "locked", "gpu-lock", "hyperframes", "seek"):
        if token not in bridge:
            raise ValueError("Contrato do bridge incompleto: " + token)
    schema = manifest.inputs_schema
    if (
        schema.get("type") != "object"
        or schema.get("additionalProperties") is not False
        or '"$ref"' in json.dumps(schema)
    ):
        raise ValueError("inputs_schema deve ser objeto fechado e local")
    try:
        Draft202012Validator.check_schema(schema)
    except Exception as exc:
        raise ValueError("inputs_schema inválido") from exc
    return raw, snapshot(files)


def details(cfg, id, version):
    check(ID, id)
    check(Version, version)
    root = regular(cfg.library_dir, "skills/" + id + "/" + version)
    if not root.is_dir():
        raise FileNotFoundError(f"{id}@{version}")
    return root, read(root / "manifest.json")


def listing(cfg):
    out = []
    for p in sorted((cfg.library_dir / "skills").glob("*/*/manifest.json")):
        if p.parent.parent.name.startswith("."):
            continue
        doc = read(p)
        out.append(
            {k: doc[k] for k in ("id", "version", "summary", "tags", "render_profile")}
        )
    return out


def instructions(cfg, id, version, reference=None):
    root, doc = details(cfg, id, version)
    if reference is not None:
        if reference not in doc["references"]:
            raise ValueError("Referência ausente do manifesto")
        return {
            "reference": reference,
            "text": regular(root, reference).read_text(encoding="utf-8"),
        }
    return {
        "manifest": doc,
        "instructions": (root / "SKILL.md").read_text(encoding="utf-8"),
        "bridge": (root / "m8-bridge.md").read_text(encoding="utf-8"),
    }


def materialize(root, manifest, hf):
    rel = manifest["id"] + "/" + manifest["version"]
    target = regular(hf, "assets/skills/" + rel)

    def verify(directory):
        for entry in manifest["runtime_files"]:
            out = regular(directory, entry["path"].removeprefix("runtime/"))
            if not out.is_file() or sha(out) != entry["sha256"]:
                raise ValueError("Falha de integridade no runtime: " + entry["path"])

    if target.exists():
        verify(target)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp) / "runtime"
        stage.mkdir()
        for entry in manifest["runtime_files"]:
            src = regular(root, entry["path"])
            dest = regular(stage, entry["path"].removeprefix("runtime/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        verify(stage)
        stage.rename(target)


def mount(cfg, hf, refs):
    profile = "dom-2d"
    seen = {}
    for skill in refs:
        id, _, version = skill["ref"].partition("@")
        if seen.setdefault(id, version) != version:
            raise ValueError("Versões de runtime conflitantes: " + id)
        root, doc = details(cfg, id, version)
        problem = next(
            Draft202012Validator(doc["inputs_schema"]).iter_errors(skill["inputs"]),
            None,
        )
        if problem:
            raise ValueError("Parâmetros da skill " + id + ": " + problem.message)
        materialize(root, doc, hf)
        profile = max(profile, doc["render_profile"], key=RANK.get)
    return profile


def unpack_zip(data, target):
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for entry in z.infolist():
            name = entry.filename.rstrip("/")
            dest = regular(target, name)
            if entry.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            total += entry.file_size
            if total > 64 * 1024 * 1024 or stat.S_ISLNK(entry.external_attr >> 16):
                raise ValueError("Arquivo compactado inválido")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(entry) as src, dest.open("xb") as out:
                shutil.copyfileobj(src, out)
    for folder in ("runtime", "references", "examples"):
        (target / folder).mkdir(exist_ok=True)


def git_source(url, commit, target):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or not parsed.hostname
        or not re.fullmatch(r"[a-f0-9]{40}", commit or "")
    ):
        raise ValueError("Use uma URL HTTPS e um commit Git imutável")
    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory) / "repo.git"

        def git(*args):
            return subprocess.run(
                ["git", "-c", "protocol.file.allow=never", *args],
                check=True,
                capture_output=True,
                timeout=120,
            ).stdout

        git("init", "--bare", str(repo))
        git("-C", str(repo), "fetch", "--depth", "1", url, commit)
        if git("-C", str(repo), "rev-parse", "FETCH_HEAD").decode().strip() != commit:
            raise ValueError("Commit divergente")
        content = git("-C", str(repo), "archive", "--format=tar", commit)
        with tarfile.open(fileobj=io.BytesIO(content)) as archive:
            for member in archive:
                dest = regular(target, member.name)
                if member.isdir():
                    dest.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(member) as src, dest.open("xb") as out:
                        shutil.copyfileobj(src, out)
                else:
                    raise ValueError("Links e arquivos especiais não são aceitos")


async def install(cfg, scheduler, source, *, render=None):
    if source.get("approve_bridge") is not True:
        raise ValueError("Aprovação administrativa do bridge obrigatória")
    root = cfg.library_dir / "skills"
    root.mkdir(parents=True, exist_ok=True)
    if sum(k in source for k in ("path", "git", "archive")) != 1:
        raise ValueError("Informe exatamente uma origem")
    with tempfile.TemporaryDirectory(dir=root, prefix=".install-") as temp:
        stage = Path(temp) / "package"
        if "path" in source:
            local = Path(source["path"])
            expected = snapshot(inventory(local))
            shutil.copytree(local, stage, symlinks=True)
        elif "git" in source:
            stage.mkdir()
            await asyncio.to_thread(
                git_source, source["git"], source.get("commit"), stage
            )
            expected = None
        else:
            stage.mkdir()
            unpack_zip(base64.b64decode(source["archive"], validate=True), stage)
            expected = source.get("snapshot_sha256")
            if not expected:
                raise ValueError("Snapshot SHA-256 obrigatório")
        doc, fingerprint = validate(stage)
        if any(
            x and x != fingerprint for x in (expected, source.get("snapshot_sha256"))
        ):
            raise ValueError("Snapshot SHA-256 divergente")
        key = doc["id"] + "@" + doc["version"]
        async with flight(root, key):
            dest = regular(root, doc["id"] + "/" + doc["version"])
            if dest.exists():
                if snapshot(inventory(dest)) != fingerprint:
                    raise ValueError("Colisão de versão: " + key)
                return {"ref": key, "sha256": fingerprint, "already_installed": True}
            rendered = []
            for example in doc["examples"]:
                cfg.projects_dir.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(
                    prefix="_m8_plano008_skill_", dir=cfg.projects_dir
                ) as project:
                    work = Path(project)
                    hf = work / "hf"
                    hf.mkdir()
                    materialize(stage, doc, hf)
                    html = regular(stage, example).read_text(encoding="utf-8")
                    if "<head>" not in html:
                        raise ValueError("Exemplo sem documento HTML")
                    (hf / "index.html").write_text(
                        html.replace("<head>", "<head>" + CSP_META, 1), encoding="utf-8"
                    )
                    out = work / "example.mp4"
                    await (render or clients.render_project_via_hf)(
                        cfg,
                        scheduler,
                        project_hf_dir=hf,
                        output_mp4=out,
                        fps=24,
                        quality="draft",
                        gpu=cfg.media8_use_nvenc,
                        render_profile=doc["render_profile"],
                    )
                    if not out.is_file() or not out.stat().st_size:
                        raise ValueError("Exemplo sem render válido")
                    rendered.append({"example": example, "sha256": sha(out)})
            dest.parent.mkdir(parents=True, exist_ok=True)
            stage.rename(dest)
            result = {
                "ref": key,
                "sha256": fingerprint,
                "examples": rendered,
                "source": source.get("git") or "snapshot",
                "commit": source.get("commit"),
                "bridge_approved": True,
            }
            write(root / ".audit" / (key + ".json"), result)
            return result
