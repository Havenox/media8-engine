"""Adaptador das receitas anteriores para a configuração editorial versionada."""

from contextlib import contextmanager
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory
from threading import RLock

from . import edit_presets as library
from .editorial_schema import ID, Resolved, check, params

COLORS = {
    "bg_paper": "paper",
    "caption_text": "caption",
    "accent": "accent",
    "ink": "ink",
    "accent_secondary": "accent_secondary",
    "warn": "warn",
    "scrim_rgba": "scrim_rgba",
}
RULES = {
    "caption_font_px": "caption.size_px",
    "caption_style": "caption.style",
    "caption_y_default": "caption.y_px",
    "caption_max_chars": "caption.max_chars",
    "caption_max_words": "caption.max_words",
    "zoom_in_duration_s": "camera.duration_s",
    "zoom_in_ease": "camera.ease",
    "zoom_min_gap_s": "camera.min_gap_s",
    "zoom_scale": "camera.scale_peak",
    "split_min_s": "split.min_s",
    "split_max_s": "split.recommended_max_s",
    "split_top_height_px": "split.top_px",
    "max_narrator_absence_s": "timing.max_absence_s",
    "graphic_start_delay_s": "timing.graphic_delay_s",
    "bgremover_keep_fg_prompts": "mask.keep",
}


def project_view(data, kit_id):
    identity = data["identity"]
    colors = {old: identity[new] for old, new in COLORS.items() if new in identity}
    rules = {
        "camera": data["camera"],
        "qa": data["qa"],
        "caption": data.get("caption", {}),
        "no_zoom_out": not data["camera"]["allow_return"],
    }
    for key, path in RULES.items():
        block, field = path.split(".")
        if field in data.get(block, {}):
            rules[key] = data[block][field]
    if "max_hold_s" in data.get("timing", {}):
        rules["max_hold_s"] = data["timing"]["max_hold_s"]
    return dict(
        data["canvas"], id=kit_id, colors=colors, rules=rules, engine_params=data
    )


def convert(raw, editorial=False):
    tokens = {
        new: raw["colors"][old]
        for old, new in COLORS.items()
        if old in raw.get("colors", {})
    }
    for old, new in (
        ("primary", "font"),
        ("secondary", "fallback_font"),
        ("font", "font"),
    ):
        if old in raw.get("fonts", {}):
            tokens[new] = raw["fonts"][old]
    patch = {"identity": tokens} if tokens else {}
    if editorial:
        for key, value in raw.get("rules", {}).items():
            if key in RULES:
                block, field = RULES[key].split(".")
                patch.setdefault(block, {})[field] = value
            elif key == "no_zoom_out":
                patch.setdefault("camera", {})["allow_return"] = not value
        if raw.get("grade_preset"):
            patch["grade"] = {"preset": raw["grade_preset"]}
        for key in ("width", "height", "fps"):
            if key in raw:
                patch.setdefault("canvas", {})[key] = raw[key]
    return patch


def legacy_kit(root, name, seen=()):
    check(ID, name, "/brand_kit")
    if name in seen:
        raise ValueError("Ciclo em inherits")
    path = library.asset(root, "brand-kits/" + name + ".json")
    if not path.exists() and name == "padrao-ouro-v2":
        return {}
    if not path.exists():
        raise ValueError("Brand-Kit inexistente: " + name)
    raw = library.read(path)
    parent = raw.get("inherits")
    return (
        library.merge(legacy_kit(root, parent, (*seen, name)), raw) if parent else raw
    )


def resolve_project(settings, project_id, spec=None):
    root = settings.library_dir
    recipe = settings.projects_dir / project_id / "recipe"
    path = recipe / "resolved-config.json"
    previous = library.read(path) if path.is_file() else {}
    if previous:
        check(Resolved, previous)
        params(previous["effective"], root, "/effective")
        if spec is None:
            return previous
    spec = spec or {}
    legacy = (recipe / "project.spec.json").is_file() and not previous
    initial = library.read(recipe / "project.spec.json") if legacy else {}
    same = not spec.get("refresh_profiles")

    def selection(key):
        requested = spec.get(key, initial.get(key))
        pinned = previous.get(key)
        if same and pinned and (key not in spec or requested == pinned.split("@")[0]):
            return pinned
        return requested

    preset = selection("edit_preset")
    if legacy and preset is None:
        preset = "media8-preset-v1@1.0.0"
    kit = selection("brand_kit")
    # Somente o compilador anterior fazia esta seleção. Congelar o resultado
    # no projeto na primeira migração, mesmo após uma troca do padrão global.
    if legacy and not kit and not spec.get("edit_preset"):
        historic = root / "brand-kits" / "consultorio-elegancia.json"
        if historic.is_file():
            kit = historic.stem
    patch = {}
    if legacy and kit and isinstance(kit, str) and "@" not in kit:
        check(ID, kit, "/brand_kit")
        if (root / "brand-kits" / (kit + ".json")).is_file():
            patch = convert(legacy_kit(root, kit), True)
            kit = None
    if kit is not None and not isinstance(kit, str):
        raise ValueError("/brand_kit: ID obrigatório")
    if kit and "@" not in kit:
        check(ID, kit, "/brand_kit")
        if not (root / "brand-kits" / kit).is_dir():
            patch = convert(legacy_kit(root, kit), legacy)
            kit = None
    local = recipe / "brand-kit.json"
    if local.exists():
        patch = library.merge(patch, convert(library.read(local), True))
    overrides = recipe / "overrides.json"
    if overrides.exists():
        raw = library.read(overrides)
        if any(
            k in raw
            for k in ("colors", "fonts", "rules", "editorial_directives", "avoid_rules")
        ):
            raw = convert(raw, True)
        patch = library.merge(patch, raw)
    if "overrides" in spec and not isinstance(spec["overrides"], dict):
        raise ValueError("/overrides: objeto obrigatório")
    if "edit_preset" in spec and not isinstance(spec["edit_preset"], str):
        raise ValueError("/edit_preset: ID obrigatório")
    if (
        same
        and preset == previous.get("edit_preset")
        and kit == previous.get("brand_kit")
    ):
        patch = library.merge(previous.get("overrides", {}), patch)
    if spec.get("captions") and not isinstance(spec["captions"], dict):
        raise ValueError("/captions: objeto obrigatório")
    if spec.get("captions"):
        fields = {
            "style": "style",
            "font_px": "size_px",
            "max_chars": "max_chars",
            "max_words": "max_words",
            "y": "y_px",
        }
        changes = {
            target: spec["captions"][source]
            for source, target in fields.items()
            if source in spec["captions"]
        }
        if changes:
            patch = library.merge(patch, {"caption": changes})
    patch = library.merge(patch, spec.get("overrides", {}))
    prior_category = (
        previous.get("category")
        if same and preset == previous.get("edit_preset")
        else None
    )
    result = library.resolve(
        root,
        project_id,
        edit_preset=preset,
        brand_kit=kit,
        category=spec.get("category", prior_category),
        overrides=patch,
        override_reason=spec.get(
            "override_reason",
            previous.get("override_reason", "")
            if patch == previous.get("overrides")
            else "",
        ),
        revision=previous.get("revision", 0) + 1,
    )
    bound = recipe / "references.json"
    if bound.is_file():
        result["evidence"] = list(dict.fromkeys([*result["evidence"], *(r["ref"] for r in library.read(bound))]))
    if (
        previous
        and same
        and previous.get("edit_preset") == preset
        and "edit_preset" not in spec
    ):
        result["selection"] = previous["selection"]
    return result


def save(recipe, resolved):
    library.write(recipe / f"resolved-config-r{resolved['revision']}.json", resolved)
    library.write(recipe / "resolved-config.json", resolved)


_PROJECT_LOCKS = {}


@contextmanager
def publication(project):
    with library.LOCK:
        lock = _PROJECT_LOCKS.setdefault(project, RLock())
    with lock:

        def files():
            patterns = (
                "recipe/*.json",
                "hf/*.json",
                "hf/index.html",
                "hf/compositions/cenas/*.html",
                "hf/assets/gerado/ultimo_quadro.png",
            )
            return {
                p.relative_to(project)
                for pattern in patterns
                for p in project.glob(pattern)
                if p.is_file()
            }

        before = files()
        with TemporaryDirectory() as tmp:
            backup = Path(tmp)
            for rel in before:
                (backup / rel).parent.mkdir(parents=True, exist_ok=True)
                copy2(project / rel, backup / rel)
            try:
                yield
            except BaseException:
                for rel in files() - before:
                    (project / rel).unlink(missing_ok=True)
                for rel in before:
                    if (
                        not (project / rel).exists()
                        or (project / rel).read_bytes() != (backup / rel).read_bytes()
                    ):
                        copy2(backup / rel, project / rel)
                raise
