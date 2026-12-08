"""Gerenciamento de Brand Kits Vivos (3 camadas, criação, evolução versionada) e Feedback Ledger por projeto."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from media8_engine.config import Settings

DEFAULTS_PADRAO_OURO_V2: dict[str, Any] = {
    "id": "padrao-ouro-v2",
    "aspect": "9:16",
    "width": 1080,
    "height": 1920,
    "fps": 30,
    "colors": {
        "bg_paper": "#FEF9F3",
        "ink": "#2A241E",
        "accent": "#E6D2A8",
        "accent_secondary": "#B8863B",
        "warn": "#FF7E6B",
        "caption_text": "#F7F4EE",
        "scrim_rgba": "rgba(10,9,7,0.84)",
    },
    "rules": {
        "caption_font_px": 66,
        "caption_single_line": True,
        "caption_max_chars": 22,
        "caption_max_words": 3,
        "caption_style": "discreta",
        "caption_y_default": 1280,
        "no_zoom_out": True,
        "zoom_in_duration_s": 0.58,
        "zoom_in_ease": "power2.inOut",
        "zoom_min_gap_s": 4.5,
        "zoom_scale": 1.15,
        "split_min_s": 5.0,
        "split_max_s": 12.0,
        "split_top_height_px": 940,
        "fg_mask_bottom_feather": "48%..68%",
        "max_narrator_absence_s": 4.0,
        "graphic_start_delay_s": 0.0,
        "bgremover_keep_fg_prompts": ["person", "microphone", "microphone stand"],
    },
}

_KIT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
_ASPECT_DIMS = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_kit_id(kit_id: str) -> str:
    clean = (kit_id or "").strip().lower()
    if not _KIT_ID_RE.match(clean):
        raise ValueError(f"kit_id inválido ({kit_id!r}): use letras minúsculas, números e hífen (2..63 chars).")
    return clean


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _dedupe_str_list(existing: list[Any], additions: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in [*(existing or []), *(additions or [])]:
        txt = str(item or "").strip()
        if txt and txt not in seen:
            seen.add(txt)
            out.append(txt)
    return out


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.part")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def resolve_brand_kit(settings: Settings, proj_dir: Path, brand_kit_id: str | None = None) -> dict[str, Any]:
    """3 camadas: Defaults Padrão Ouro v2 -> library/brand-kits/<id>.json -> recipe/overrides.json."""
    merged = json.loads(json.dumps(DEFAULTS_PADRAO_OURO_V2))
    kit_name = brand_kit_id or "consultorio-elegancia"
    lib_kit = settings.library_dir / "brand-kits" / f"{kit_name}.json"
    if lib_kit.is_file():
        data = json.loads(lib_kit.read_text(encoding="utf-8"))
        if data.get("inherits") and (settings.library_dir / "brand-kits" / f"{data['inherits']}.json").is_file():
            parent_data = json.loads((settings.library_dir / "brand-kits" / f"{data['inherits']}.json").read_text(encoding="utf-8"))
            merged = deep_merge(merged, parent_data)
        merged = deep_merge(merged, data)

    proj_kit = proj_dir / "recipe" / "brand-kit.json"
    if proj_kit.is_file():
        merged = deep_merge(merged, json.loads(proj_kit.read_text(encoding="utf-8")))

    overrides = proj_dir / "recipe" / "overrides.json"
    if overrides.is_file():
        merged = deep_merge(merged, json.loads(overrides.read_text(encoding="utf-8")))
    return merged


def list_brand_kits(settings: Settings) -> list[dict[str, Any]]:
    """Lista Brand Kits em library/brand-kits/ com resumo de cores, versão e diretivas."""
    kits_dir = settings.library_dir / "brand-kits"
    out: list[dict[str, Any]] = []
    if kits_dir.is_dir():
        for p in sorted(kits_dir.glob("*.json")):
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                kit_id = str(raw.get("id") or p.stem)
                resolved = resolve_brand_kit(settings, settings.projects_dir / "__nonexistent__", kit_id)
                out.append(
                    {
                        "id": kit_id,
                        "name": raw.get("name") or kit_id,
                        "version": int(raw.get("version") or 1),
                        "updated_at": raw.get("updated_at"),
                        "inherits": raw.get("inherits"),
                        "aspect": resolved.get("aspect", "9:16"),
                        "colors": resolved.get("colors", {}),
                        "grade_preset": raw.get("grade_preset", "natural"),
                        "editorial_directives_count": len(resolved.get("editorial_directives") or []),
                        "avoid_rules_count": len(resolved.get("avoid_rules") or []),
                    }
                )
            except Exception:
                continue
    if not out:
        out.append(
            {
                "id": DEFAULTS_PADRAO_OURO_V2["id"],
                "name": "Padrão Ouro v2 (Default)",
                "version": 1,
                "inherits": None,
                "aspect": DEFAULTS_PADRAO_OURO_V2["aspect"],
                "colors": DEFAULTS_PADRAO_OURO_V2["colors"],
                "grade_preset": "natural",
                "editorial_directives_count": 0,
                "avoid_rules_count": 0,
            }
        )
    return out


def get_brand_kit_detail(settings: Settings, kit_id: str) -> dict[str, Any]:
    """Retorna Brand Kit resolvido (com herança aplicada) ou FileNotFoundError se não existir."""
    if not kit_id or any(c in kit_id for c in ("/", "\\", "..")):
        raise ValueError("kit_id inválido")
    lib_kit = settings.library_dir / "brand-kits" / f"{kit_id}.json"
    if not lib_kit.is_file():
        if kit_id == DEFAULTS_PADRAO_OURO_V2["id"]:
            return json.loads(json.dumps(DEFAULTS_PADRAO_OURO_V2))
        raise FileNotFoundError(f"Brand kit não encontrado: {kit_id}")
    return resolve_brand_kit(settings, settings.projects_dir / "__nonexistent__", kit_id)


def create_brand_kit(settings: Settings, payload: dict[str, Any]) -> dict[str, Any]:
    """Cria novo Brand Kit versionado em library/brand-kits/<id>.json."""
    kit_id = validate_kit_id(str(payload.get("id") or ""))
    kits_dir = settings.library_dir / "brand-kits"
    target = kits_dir / f"{kit_id}.json"
    overwrite = bool(payload.get("overwrite", False))
    if target.exists() and not overwrite:
        raise FileExistsError(f"Brand kit {kit_id!r} já existe. Use PATCH para evoluir ou overwrite=true.")

    inherits = payload.get("inherits")
    if inherits:
        inherits = validate_kit_id(str(inherits))
        parent_file = kits_dir / f"{inherits}.json"
        if inherits != DEFAULTS_PADRAO_OURO_V2["id"] and not parent_file.is_file():
            raise FileNotFoundError(f"Brand kit pai ({inherits!r}) não encontrado.")

    aspect = str(payload.get("aspect") or "9:16")
    w, h = _ASPECT_DIMS.get(aspect, (1080, 1920))
    now = _utc_iso()
    kit_doc: dict[str, Any] = {
        "id": kit_id,
        "name": str(payload.get("name") or kit_id),
        "version": 1,
        "updated_at": now,
        "inherits": inherits,
        "aspect": aspect,
        "width": w,
        "height": h,
        "colors": dict(payload.get("colors") or {}),
        "fonts": dict(payload.get("fonts") or {}),
        "rules": dict(payload.get("rules") or {}),
        "grade_preset": str(payload.get("grade_preset") or "natural"),
        "editorial_directives": _dedupe_str_list([], payload.get("editorial_directives") or []),
        "avoid_rules": _dedupe_str_list([], payload.get("avoid_rules") or []),
        "reference_sources": list(payload.get("reference_sources") or []),
        "changelog": [
            {
                "version": 1,
                "timestamp": now,
                "source_project": payload.get("source_project"),
                "reason": str(payload.get("reason") or "Criação inicial"),
                "patch_keys": sorted(k for k in ("colors", "fonts", "rules", "editorial_directives", "avoid_rules") if payload.get(k)),
            }
        ],
    }
    if payload.get("third_party_voice"):
        kit_doc["third_party_voice"] = dict(payload["third_party_voice"])

    _atomic_write_json(target, kit_doc)
    return {
        "created": True,
        "kit_id": kit_id,
        "version": 1,
        "path": str(target),
        "resolved": resolve_brand_kit(settings, settings.projects_dir / "__nonexistent__", kit_id),
    }


def evolve_brand_kit(settings: Settings, kit_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Aplica evolução incremental em um Brand Kit existente, incrementando versão e changelog."""
    clean_id = validate_kit_id(kit_id)
    if clean_id == DEFAULTS_PADRAO_OURO_V2["id"] and not bool(payload.get("allow_base_edit", False)):
        raise PermissionError("Edição direta de 'padrao-ouro-v2' bloqueada. Passe allow_base_edit=true após aprovação explícita.")

    target = settings.library_dir / "brand-kits" / f"{clean_id}.json"
    if not target.is_file():
        raise FileNotFoundError(f"Brand kit não encontrado: {clean_id}")

    doc = json.loads(target.read_text(encoding="utf-8"))
    new_version = int(doc.get("version") or 1) + 1
    now = _utc_iso()

    patch_keys: list[str] = []
    if payload.get("name"):
        doc["name"] = str(payload["name"])
        patch_keys.append("name")
    if payload.get("grade_preset"):
        doc["grade_preset"] = str(payload["grade_preset"])
        patch_keys.append("grade_preset")
    for dict_key in ("colors", "fonts", "rules", "third_party_voice"):
        sub_patch = payload.get(dict_key)
        if isinstance(sub_patch, dict) and sub_patch:
            doc[dict_key] = deep_merge(doc.get(dict_key) or {}, sub_patch)
            patch_keys.append(dict_key)

    add_dirs = payload.get("add_editorial_directives") or []
    if add_dirs:
        doc["editorial_directives"] = _dedupe_str_list(doc.get("editorial_directives") or [], add_dirs)
        patch_keys.append("editorial_directives")

    add_avoid = payload.get("add_avoid_rules") or []
    if add_avoid:
        doc["avoid_rules"] = _dedupe_str_list(doc.get("avoid_rules") or [], add_avoid)
        patch_keys.append("avoid_rules")

    add_refs = payload.get("add_reference_sources") or []
    if add_refs:
        refs = list(doc.get("reference_sources") or [])
        refs.extend(add_refs)
        doc["reference_sources"] = refs
        patch_keys.append("reference_sources")

    doc["version"] = new_version
    doc["updated_at"] = now
    changelog = list(doc.get("changelog") or [])
    changelog.append(
        {
            "version": new_version,
            "timestamp": now,
            "source_project": payload.get("source_project"),
            "reason": str(payload.get("reason") or "Evolução incremental por revisão"),
            "patch_keys": patch_keys,
        }
    )
    doc["changelog"] = changelog[-50:]

    _atomic_write_json(target, doc)
    return {
        "evolved": True,
        "kit_id": clean_id,
        "version": new_version,
        "patch_keys": patch_keys,
        "resolved": resolve_brand_kit(settings, settings.projects_dir / "__nonexistent__", clean_id),
    }


def list_project_feedback(settings: Settings, project_id: str) -> dict[str, Any]:
    proj_dir = settings.projects_dir / project_id
    if not proj_dir.is_dir():
        raise FileNotFoundError(f"Projeto não encontrado: {project_id}")
    log_file = proj_dir / "recipe" / "feedback_log.jsonl"
    entries: list[dict[str, Any]] = []
    if log_file.is_file():
        for raw in log_file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    overrides_file = proj_dir / "recipe" / "overrides.json"
    overrides = json.loads(overrides_file.read_text(encoding="utf-8")) if overrides_file.is_file() else {}
    return {"project_id": project_id, "count": len(entries), "entries": entries, "overrides": overrides}


def record_project_feedback(settings: Settings, project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Registra ajuste da rodada em feedback_log.jsonl, aplica overrides.json e opcionalmente evolui Brand Kit."""
    proj_dir = settings.projects_dir / project_id
    if not proj_dir.is_dir():
        raise FileNotFoundError(f"Projeto não encontrado: {project_id}")

    recipe_dir = proj_dir / "recipe"
    recipe_dir.mkdir(parents=True, exist_ok=True)
    existing = list_project_feedback(settings, project_id)
    next_round = max((int(e.get("round") or 0) for e in existing["entries"]), default=0) + 1

    rule_patch = dict(payload.get("rule_patch") or {})
    top_level_reserved = {"colors", "fonts", "rules", "third_party_voice", "grade_preset", "aspect", "editorial_directives", "avoid_rules"}
    top_rule_keys = {k: v for k, v in rule_patch.items() if k not in top_level_reserved}
    normalized_patch = {k: v for k, v in rule_patch.items() if k in top_level_reserved}
    if top_rule_keys:
        normalized_patch["rules"] = deep_merge(normalized_patch.get("rules") or {}, top_rule_keys)

    add_dirs = list(payload.get("add_editorial_directives") or [])
    add_avoid = list(payload.get("add_avoid_rules") or [])
    promote_kit = payload.get("promote_to_brand_kit")
    apply_override = bool(payload.get("apply_override", True))

    overrides_updated = False
    if apply_override and (normalized_patch or add_dirs or add_avoid):
        ov_path = recipe_dir / "overrides.json"
        ov_data = existing["overrides"] if isinstance(existing["overrides"], dict) else {}
        if normalized_patch:
            ov_data = deep_merge(ov_data, normalized_patch)
        if add_dirs:
            ov_data["editorial_directives"] = _dedupe_str_list(ov_data.get("editorial_directives") or [], add_dirs)
        if add_avoid:
            ov_data["avoid_rules"] = _dedupe_str_list(ov_data.get("avoid_rules") or [], add_avoid)
        _atomic_write_json(ov_path, ov_data)
        overrides_updated = True

    evolved_info: dict[str, Any] | None = None
    if promote_kit:
        evolve_payload: dict[str, Any] = {
            "source_project": project_id,
            "reason": str(payload.get("note") or ""),
            "add_editorial_directives": add_dirs,
            "add_avoid_rules": add_avoid,
            "allow_base_edit": bool(payload.get("allow_base_edit", False)),
        }
        for k in ("colors", "fonts", "rules", "third_party_voice"):
            if isinstance(normalized_patch.get(k), dict):
                evolve_payload[k] = normalized_patch[k]
        if normalized_patch.get("grade_preset"):
            evolve_payload["grade_preset"] = normalized_patch["grade_preset"]
        evolved_info = evolve_brand_kit(settings, str(promote_kit), evolve_payload)

    entry = {
        "round": next_round,
        "timestamp": _utc_iso(),
        "scope": str(payload.get("scope") or "project"),
        "note": str(payload.get("note") or ""),
        "rule_patch": rule_patch,
        "add_editorial_directives": add_dirs,
        "add_avoid_rules": add_avoid,
        "overrides_updated": overrides_updated,
        "promoted_to_brand_kit": promote_kit,
        "promoted_version": evolved_info["version"] if evolved_info else None,
    }
    log_file = recipe_dir / "feedback_log.jsonl"
    with log_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    return {
        "project_id": project_id,
        "round": next_round,
        "entry": entry,
        "overrides_updated": overrides_updated,
        "brand_kit_evolved": evolved_info,
    }
