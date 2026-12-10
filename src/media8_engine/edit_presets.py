"""Biblioteca versionada. O padrão é somente um ID de edit-preset."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from uuid import uuid4

from .editorial_schema import (
    ID,
    Resolved,
    Version,
    asset,
    check,
    leaves,
    params,
    validate,
)

LOCK = RLock()
SEED = Path(__file__).parent / "seed" / "edit-presets"
KINDS = {"edit-preset": "edit-presets", "Brand-Kit": "brand-kits"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + uuid4().hex + ".part")
    try:
        tmp.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False),
            encoding="utf-8",
        )
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def ref(doc):
    return doc["id"] + "@" + doc["version"]


def publish(root, doc):
    validate(doc, root)
    path = asset(root, f"{KINDS[doc['type']]}/{doc['id']}/{doc['version']}.json")
    with LOCK:
        if path.exists():
            if read(path) != doc:
                raise ValueError(f"{ref(doc)}: revisão já publicada")
        else:
            write(path, doc)
    return doc


def initialize(root):
    with LOCK:
        state = root / "editorial.json"
        if not state.exists():
            write(state, {"default_edit_preset_id": "media8-preset-v1", "audit": []})
        for path in SEED.glob("*/*.json"):
            if not (root / "edit-presets" / path.parent.name / path.name).exists():
                publish(root, read(path))
        return read(state)


def get(root, key, kind="edit-preset"):
    check(str, key, "/id")
    name, sep, version = key.partition("@")
    check(ID, name, "/id")
    directory = asset(root, KINDS[kind] + "/" + name)
    if sep:
        check(Version, version, "/version")
    else:
        versions = [p.stem for p in directory.glob("*.json")]
        if not versions:
            raise ValueError(f"{kind} inexistente: {key}")
        version = max(
            versions, key=lambda s: tuple(map(int, check(Version, s).split(".")))
        )
    path = asset(root, f"{KINDS[kind]}/{name}/{version}.json")
    if not path.is_file():
        raise ValueError(f"{kind} inexistente: {key}")
    doc = validate(read(path), root)
    if doc["type"] != kind or ref(doc) != name + "@" + version:
        raise ValueError(f"Publicação inconsistente: {key}")
    return doc


def catalog(root, kind="edit-preset"):
    initialize(root)
    return [
        get(root, p.parent.name + "@" + p.stem, kind)
        for p in sorted((root / KINDS[kind]).glob("*/*.json"))
    ]


def set_default(root, name, reason):
    check(ID, name, "/default_edit_preset_id")
    if not reason.strip():
        raise ValueError("/reason: justificativa obrigatória")
    with LOCK:
        state = initialize(root)
        doc = get(root, name)
        state["audit"].append(
            {
                "at": datetime.now(UTC).isoformat(),
                "actor": "admin",
                "previous": state["default_edit_preset_id"],
                "selected": ref(doc),
                "reason": reason,
            }
        )
        state["default_edit_preset_id"] = name
        write(root / "editorial.json", state)
        return state


def merge(base, changes):
    result = deepcopy(base)
    for key, val in changes.items():
        if (
            isinstance(val, dict)
            and isinstance(result.get(key), dict)
            and val.get("enabled") is not False
        ):
            result[key] = merge(result[key], val)
        else:
            result[key] = deepcopy(val)
    return result


def derive(root, parent, patch):
    old = get(root, parent)
    new = merge(old, patch)
    if new["type"] != "edit-preset" or ref(new) == ref(old):
        raise ValueError("Informe novo id ou versão de edit-preset")
    new["parent"] = ref(old)
    before, after = dict(leaves(old)), dict(leaves(new))
    return {
        "preset": publish(root, new),
        "diff": {
            p: {"before": before.get(p), "after": after.get(p)}
            for p in sorted(before.keys() | after.keys())
            if before.get(p) != after.get(p)
        },
    }


def resolve(
    root,
    project_id,
    *,
    edit_preset=None,
    brand_kit=None,
    category=None,
    overrides=None,
    override_reason="",
    revision=1,
    render_profile="dom-2d",
):
    check(str, override_reason, "/override_reason")
    state = initialize(root)
    selected = state["default_edit_preset_id"] if edit_preset is None else edit_preset
    preset = get(root, selected)
    kit = get(root, brand_kit, "Brand-Kit") if brand_kit is not None else None
    category = (
        preset["category"] if category is None else check(ID, category, "/category")
    )
    locks = preset.get("locked_params", [])
    effective = deepcopy(preset["engine_params"])
    origins = {p: ref(preset) + "#/engine_params" + p for p, v in leaves(effective)}
    discarded = {}

    def reject(path, source, value, reason):
        discarded.setdefault(path, []).append(
            {"source": source, "value": value, "reason": reason}
        )

    def apply(patch, source, reason):
        for path, value in leaves(patch):
            block, _, key = path[1:].partition("/")
            where = "/" + block
            keys = key.split("/") if key else []
            disable = key == "enabled" and value is False
            locked = any(
                path == lock
                or path.startswith(lock + "/")
                or (disable and lock.startswith(where + "/"))
                for lock in locks
            )
            if reason == "category_mismatch":
                reject(path, source + path, value, reason)
                continue
            if locked and reason == "editorial_defaults":
                reject(path, source + path, value, "locked_params")
                continue
            if (
                reason == "project_override"
                and (
                    locked
                    or (block == "identity" and kit and key in kit["identity_tokens"])
                )
                and not override_reason.strip()
            ):
                raise ValueError(f"{path}: override_reason obrigatório")
            if disable:
                for p, v in leaves(effective.get(block, {}), where):
                    reject(p, origins.pop(p), v, reason)
                effective[block] = {}
            elif path in origins:
                reject(
                    path,
                    origins[path],
                    dict(leaves(effective))[path],
                    reason,
                )
            if key:
                target = effective.setdefault(block, {})
                for parent in keys[:-1]:
                    target = target.setdefault(parent, {})
                target[keys[-1]] = deepcopy(value)
            else:
                effective[block] = deepcopy(value)
            origins[path] = source + path

    if kit:
        apply({"identity": kit["identity_tokens"]}, ref(kit) + "#", "identity_tokens")
        for k in kit["identity_tokens"]:
            origins["/identity/" + k] = ref(kit) + "#/identity_tokens/" + k
        for cat, patch in kit["editorial_defaults"].items():
            apply(
                patch,
                ref(kit) + "#/editorial_defaults/" + cat,
                "editorial_defaults" if cat == category else "category_mismatch",
            )
    overrides = {} if overrides is None else overrides
    params(check(dict, overrides, "/overrides"), root, "/overrides", True)
    apply(overrides, f"overrides.json@{revision}#", "project_override")
    params(effective, root, "/effective")
    result = {
        "schema_version": 1,
        "project_id": project_id,
        "revision": revision,
        "category": category,
        "selection": "default" if edit_preset is None else "explicit",
        "edit_preset": ref(preset),
        "brand_kit": ref(kit) if kit else None,
        "evidence": preset.get("reference_revisions", []),
        "skills_used": preset["skill_refs"],
        "motion_modules": preset["motion_modules"],
        "render_profile": render_profile,
        "inputs_manifest": f"inputs-r{revision}.json",
        "events": f"events-r{revision}.json",
        "overrides": overrides,
        "override_reason": override_reason,
        "effective": effective,
        "field_provenance": origins,
        "discarded": discarded,
        "locked_params": locks,
    }
    check(Resolved, result)
    return result


def evolve_kit(root, key, patch):
    old = get(root, key, "Brand-Kit")
    new = merge(old, patch)
    if new["type"] != "Brand-Kit" or new["id"] != old["id"]:
        raise ValueError("Identidade da publicação inválida")
    if "version" not in patch:
        major, minor, build = old["version"].split(".")
        new["version"] = f"{major}.{minor}.{int(build) + 1}"
    return publish(root, new)
