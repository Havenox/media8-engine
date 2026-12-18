"""Camada aditiva de Perfis Complementares (Overlay Profiles) combináveis e descoberta por aliases."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import portalocker
from pydantic import Field

from . import asset_library, edit_presets, skill_registry
from .config import Settings
from .editorial_schema import Closed, ID, Ref, SkillRef, Version, check
from .skill_registry import regular

_SEMVER_KEY = asset_library._semver_key


class OverlayDefaults(Closed):
    brand_kit: Ref | None = None
    voice_profile: str | None = None
    allow_voice_override: bool = True


class OverlayProfile(Closed):
    schema_version: Literal[1] = 1
    type: Literal["overlay-profile"] = "overlay-profile"
    id: ID
    version: Version
    name: str = Field(min_length=1)
    description: str = ""
    aliases: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    defaults: OverlayDefaults = Field(default_factory=OverlayDefaults)
    assets: dict[str, Ref] = Field(default_factory=dict)
    skills: list[SkillRef] = Field(default_factory=list)
    motion_defaults: list[dict[str, Any]] = Field(default_factory=list)
    editorial_notes: list[str] = Field(default_factory=list)


def overlay_root(cfg: Settings) -> Path:
    return cfg.library_dir / "overlay-profiles"


def normalize_alias(raw: str) -> str:
    cleaned = re.sub(r"[\s_]+", "-", str(raw or "").strip().casefold())
    return re.sub(r"-{2,}", "-", cleaned).strip("-")


def _publish_lock(cfg: Settings):
    locks = overlay_root(cfg) / ".locks"
    locks.mkdir(parents=True, exist_ok=True)
    return portalocker.Lock(locks / "publish.lock", mode="ab", timeout=120)


def _iter_profile_files(cfg: Settings):
    root = overlay_root(cfg)
    if not root.is_dir():
        return
    for path in sorted(root.glob("*/*.json")):
        if path.parent.name.startswith(".") or path.name.startswith("."):
            continue
        yield path


def _validate_dependencies(cfg: Settings, profile: OverlayProfile) -> None:
    if profile.defaults.brand_kit:
        try:
            edit_presets.get(cfg.library_dir, profile.defaults.brand_kit, "Brand-Kit")
        except Exception as exc:
            raise ValueError(
                f"Brand-Kit padrão ausente: {profile.defaults.brand_kit}"
            ) from exc

    for key, ref in profile.assets.items():
        asset_id, _, version = ref.partition("@")
        try:
            asset_library.get_manifest(cfg, asset_id, version)
        except Exception as exc:
            raise ValueError(
                f"Asset ausente na Asset Library ({key}={ref})"
            ) from exc

    for skill in profile.skills:
        skill_id, _, version = skill.ref.partition("@")
        try:
            skill_registry.details(cfg, skill_id, version)
        except Exception as exc:
            raise ValueError(
                f"Skill ausente no Skill Registry: {skill.ref}"
            ) from exc


def publish_overlay_profile(cfg: Settings, raw_doc: dict[str, Any]) -> dict[str, Any]:
    normalized_input = dict(raw_doc)
    normalized_input.setdefault("schema_version", 1)
    normalized_input.setdefault("type", "overlay-profile")
    profile = check(OverlayProfile, normalized_input)

    seen_aliases: list[str] = []
    for alias in profile.aliases:
        norm = normalize_alias(alias)
        if not norm:
            raise ValueError(f"Alias inválido: {alias!r}")
        if norm not in seen_aliases:
            seen_aliases.append(norm)
    if profile.id not in seen_aliases:
        seen_aliases.insert(0, profile.id)

    doc = {**profile.model_dump(), "aliases": seen_aliases}
    _validate_dependencies(cfg, profile)

    root = overlay_root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    with _publish_lock(cfg):
        for existing_path in _iter_profile_files(cfg):
            existing = check(OverlayProfile, edit_presets.read(existing_path)).model_dump()
            if existing["id"] == profile.id:
                continue
            other_aliases = {normalize_alias(a) for a in existing.get("aliases", [])}
            other_aliases.add(existing["id"])
            overlap = set(seen_aliases) & other_aliases
            if overlap:
                raise FileExistsError(
                    f"Colisão de alias {sorted(overlap)} com overlay-profile existente '{existing['id']}'"
                )

        target = regular(root, f"{profile.id}/{profile.version}.json")
        if target.is_file():
            existing = check(OverlayProfile, edit_presets.read(target)).model_dump()
            if existing != doc:
                raise FileExistsError(
                    f"Colisão de versão imutável: {profile.id}@{profile.version} já existe com outro conteúdo"
                )
            return {
                **existing,
                "ref": f"{profile.id}@{profile.version}",
                "already_published": True,
            }

        edit_presets.write(target, doc)
        return {
            **doc,
            "ref": f"{profile.id}@{profile.version}",
            "already_published": False,
        }


def get_overlay_profile(
    cfg: Settings, key: str
) -> tuple[dict[str, Any], str | None]:
    raw = str(key or "").strip()
    if not raw:
        raise FileNotFoundError("Identificador de overlay-profile vazio")

    if "@" in raw:
        raw_id, _, version = raw.partition("@")
        norm_id = normalize_alias(raw_id)
        check(Version, version, "/version")
        direct = overlay_root(cfg) / raw_id / f"{version}.json"
        if direct.is_file():
            doc = check(OverlayProfile, edit_presets.read(direct)).model_dump()
            return doc, None
        for path in _iter_profile_files(cfg):
            doc = check(OverlayProfile, edit_presets.read(path)).model_dump()
            if doc["version"] != version:
                continue
            if doc["id"] == norm_id or norm_id in {
                normalize_alias(a) for a in doc.get("aliases", [])
            }:
                matched = None if doc["id"] == raw_id else raw_id
                return doc, matched
        raise FileNotFoundError(f"Overlay-profile não encontrado: {raw}")

    norm = normalize_alias(raw)
    matches: list[tuple[dict[str, Any], str | None]] = []
    for path in _iter_profile_files(cfg):
        doc = check(OverlayProfile, edit_presets.read(path)).model_dump()
        if doc["id"] == raw or doc["id"] == norm:
            matches.append((doc, None if doc["id"] == raw else raw))
        elif norm in {normalize_alias(a) for a in doc.get("aliases", [])}:
            matches.append((doc, raw))
    if not matches:
        raise FileNotFoundError(f"Overlay-profile não encontrado: {raw}")
    best_doc, matched_alias = max(
        matches, key=lambda pair: _SEMVER_KEY(pair[0]["version"])
    )
    return best_doc, matched_alias


def list_overlay_profiles(
    cfg: Settings,
    *,
    alias: str | None = None,
    tag: str | None = None,
    brand_kit: str | None = None,
    q: str | None = None,
    latest_only: bool = True,
) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    alias_norm = normalize_alias(alias) if alias else None
    kit_norm = brand_kit.casefold() if brand_kit else None
    for path in _iter_profile_files(cfg):
        doc = check(OverlayProfile, edit_presets.read(path)).model_dump()
        if alias_norm:
            aliases = {normalize_alias(a) for a in doc.get("aliases", [])}
            aliases.add(doc["id"])
            if alias_norm not in aliases:
                continue
        if tag and tag.casefold() not in {t.casefold() for t in doc.get("tags", [])}:
            continue
        if kit_norm:
            kit = (doc.get("defaults") or {}).get("brand_kit") or ""
            if kit_norm not in kit.casefold():
                continue
        if q:
            needle = q.casefold()
            hay = " ".join(
                [
                    doc["id"],
                    doc["name"],
                    doc.get("description", ""),
                    *doc.get("aliases", []),
                    *doc.get("tags", []),
                ]
            ).casefold()
            if needle not in hay:
                continue
        grouped.setdefault(doc["id"], []).append(doc)

    items: list[dict[str, Any]] = []
    for profile_id in sorted(grouped):
        versions = sorted(grouped[profile_id], key=lambda item: _SEMVER_KEY(item["version"]))
        selected = [versions[-1]] if latest_only else versions
        for doc in selected:
            items.append({**doc, "ref": f"{doc['id']}@{doc['version']}"})
    return items


def resolve_overlay_profiles(
    cfg: Settings,
    refs: list[str],
    *,
    explicit_brand_kit: str | None = None,
    explicit_voice: str | None = None,
) -> dict[str, Any]:
    profiles: list[dict[str, Any]] = []
    resolved_refs: list[str] = []
    matched_aliases: dict[str, str] = {}
    seen_versions: dict[str, str] = {}
    merged_assets: dict[str, str] = {}
    merged_skills: dict[str, dict[str, Any]] = {}
    motion_defaults: list[dict[str, Any]] = []
    effective_brand_kit = explicit_brand_kit
    effective_voice = explicit_voice

    for raw in refs:
        doc, alias_hit = get_overlay_profile(cfg, raw)
        pid = doc["id"]
        ver = doc["version"]
        if seen_versions.setdefault(pid, ver) != ver:
            raise ValueError(
                f"Versões conflitantes para overlay-profile '{pid}': {seen_versions[pid]} vs {ver}"
            )
        ref = f"{pid}@{ver}"
        if ref in resolved_refs:
            continue
        profiles.append(doc)
        resolved_refs.append(ref)
        if alias_hit:
            matched_aliases[raw] = ref
        defaults = doc.get("defaults") or {}
        if effective_brand_kit is None and defaults.get("brand_kit"):
            effective_brand_kit = defaults["brand_kit"]
        if effective_voice is None and defaults.get("voice_profile"):
            effective_voice = defaults["voice_profile"]
        for key, asset_ref in (doc.get("assets") or {}).items():
            merged_assets.setdefault(key, f"library:{asset_ref}")
        for skill in doc.get("skills") or []:
            merged_skills.setdefault(skill["ref"], skill)
        for item in doc.get("motion_defaults") or []:
            motion_defaults.append(dict(item))

    return {
        "profiles": profiles,
        "resolved_refs": resolved_refs,
        "matched_aliases": matched_aliases,
        "effective_defaults": {
            "brand_kit": effective_brand_kit,
            "voice_profile": effective_voice,
        },
        "assets": merged_assets,
        "skills": list(merged_skills.values()),
        "motion_defaults": motion_defaults,
    }
