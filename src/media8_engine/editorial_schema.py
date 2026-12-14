"""Contratos de publicação e validação de alterações parciais."""

from pathlib import Path, PureWindowsPath
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

ID = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]
Version = Annotated[str, Field(pattern=r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")]
Ref = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}@\d+\.\d+\.\d+$")]
Label = Annotated[str, Field(min_length=1, pattern=r"^[\p{L}\p{N} _.-]+$")]
Color = Annotated[str, Field(pattern=r"^#[a-fA-F0-9]{6}([a-fA-F0-9]{2})?$")]
Pos = Annotated[int, Field(gt=0)]
Px = Annotated[int, Field(ge=0)]
Secs = Annotated[float, Field(ge=0)]
Scale = Annotated[float, Field(gt=0)]
Peak = Annotated[float, Field(ge=-99, le=0)]
Filter = Annotated[str, Field(pattern=r"^([a-z-]+\([0-9.% ]+\) *)+$|^none$")]


class Closed(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Canvas(Closed):
    width: Pos
    height: Pos
    fps: Scale


class Identity(Closed):
    font: Label
    fallback_font: Label
    paper: Color
    ink: Color
    accent: Color
    caption: Color
    logo: str
    watermark: str
    tone: Label
    accent_secondary: Color = Field(default=None)
    warn: Color = Field(default=None)
    scrim_rgba: Annotated[str, Field(pattern=r"^rgba\([0-9., ]+\)$")] = Field(
        default=None
    )
    quote_font: Label = Field(default=None)


class Camera(Closed):
    allow_return: bool
    min_duration_s: Secs
    duration_s: Scale
    scale_from: Scale
    scale_peak: Scale
    ease: Annotated[
        str,
        Field(
            pattern=r"^(none|linear|(power[0-4]|sine|expo|circ|back|bounce|elastic)\.(in|out|inOut))$"
        ),
    ]
    min_gap_s: Secs
    auto_start_s: Secs
    auto_extra_gap_s: Secs
    lock_split: bool
    min_scale: Scale
    reset_on_cut: bool


class QA(Closed):
    safe_box: Annotated[list[Px], Field(min_length=4, max_length=4)]
    silence_s: Secs
    black_s: Secs
    lufs: Annotated[float, Field(ge=-70, le=-5)]
    tolerance_lu: Secs
    peak_dbtp: Peak
    normalize: bool
    normalize_tp: Annotated[float, Field(ge=-9, le=0)]
    ignore_tail_silence: bool
    intentional_silences: list[
        Annotated[list[Secs], Field(min_length=2, max_length=2)]
    ] = Field(default=None)
    severities: dict[
        Literal["black", "silence", "peak", "lufs", "safe_box"],
        Literal["warning", "error"],
    ] = Field(default=None)


class Feature(Closed):
    enabled: bool


class Timing(Feature):
    max_hold_s: Secs
    max_absence_s: Secs
    graphic_delay_s: Secs
    end_card_s: Scale = Field(default=None)
    transitions: dict[ID, Secs] = Field(default=None)


class Broll(Feature):
    min_s: Secs
    max_s: Scale


class Split(Feature):
    min_s: Secs
    recommended_max_s: Scale
    top_px: Pos
    media_px: Pos
    feather: Annotated[
        list[Annotated[float, Field(ge=0, le=1)]], Field(min_length=3, max_length=3)
    ]
    filter: Filter
    object_position: Annotated[str, Field(pattern=r"^\d+% \d+%$")] = Field(default=None)


class Caption(Feature):
    style: Literal["discreta", "padrao", "behind_subject", "kinetic"]
    size_px: Pos
    y_px: Px
    max_lines: Pos
    max_words: Pos
    max_chars: Pos
    min_size_px: Pos
    margin_px: Px
    safe_width_px: Pos = Field(default=None)
    alternate_y_px: list[Px] = Field(default=None)
    shadow: Annotated[str, Field(pattern=r"^[0-9pxrgba(),. -]+$")] = Field(default=None)
    standard_shadow: Annotated[str, Field(pattern=r"^[0-9pxrgba(),. -]+$")] = Field(
        default=None
    )
    standard_color: Color = Field(default=None)
    standard_weight: Pos = Field(default=None)
    stroke_px: Px = Field(default=None)
    weight: Annotated[int, Field(ge=1, le=1000)] = Field(default=None)


class Grade(Feature):
    preset: Label
    quote_filter: Filter


class Mask(Feature):
    keep: list[Label]
    exclude: list[Label] = Field(default=None)
    feather_px: Px = Field(default=None)


class Audio(Feature):
    voice: Literal["original", "mute"]
    sfx: Literal["motion", "fala"]
    min_gap_s: Secs = Field(default=None)
    gain_db: Annotated[float, Field(ge=-96, le=24)] = Field(default=None)


class Cuts(Closed):
    style: Literal["dynamic", "steady", "manual"]


BLOCKS = {
    "canvas": Canvas,
    "identity": Identity,
    "camera": Camera,
    "qa": QA,
    "timing": Timing,
    "broll": Broll,
    "split": Split,
    "caption": Caption,
    "grade": Grade,
    "mask": Mask,
    "audio": Audio,
    "cuts": Cuts,
}
REQUIRED = ("canvas", "identity", "camera", "qa")


class SkillRef(Closed):
    ref: Ref
    inputs: dict[str, Any]


class Publication(Closed):
    schema_version: Literal[1]
    id: ID
    version: Version


class EditPreset(Publication):
    type: Literal["edit-preset"]
    category: ID
    locked_params: list[str] = Field(default_factory=list)
    engine_params: dict[str, Any]
    reference_revisions: list[
        Annotated[str, Field(pattern=r"^[a-z0-9_-]+@\d+\.\d+\.\d+#r[1-9]\d*$")]
    ] = Field(default_factory=list)
    skill_refs: list[SkillRef]
    motion_modules: list[Ref]
    editorial_notes: list[str]
    parent: Ref = Field(default=None)


class VoiceBrandBlock(Closed):
    profile_id: str | None = None
    profile_name: str | None = None
    default_engine: str | None = None
    fallback_engine: str | None = None
    default_model_size: str | None = None
    language: str | None = None
    instruct: str | None = None
    effects_preset_id: str | None = None
    effects_chain: list[dict[str, Any]] | None = None
    max_chunk_chars: int | None = Field(default=None, ge=100, le=5000)
    crossfade_ms: int | None = Field(default=None, ge=0, le=500)
    phonetic_glossary: dict[str, str] | None = None


class BrandKit(Publication):
    type: Literal["Brand-Kit"]
    identity_tokens: dict[str, Any]
    editorial_defaults: dict[ID, dict[str, Any]]
    voice: VoiceBrandBlock | None = None


class Discarded(Closed):
    source: str
    value: Any
    reason: Literal[
        "identity_tokens",
        "category_mismatch",
        "locked_params",
        "editorial_defaults",
        "project_override",
    ]


class Resolved(Closed):
    schema_version: Literal[1]
    project_id: Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-][a-zA-Z0-9_.-]*$")]
    revision: Pos
    category: ID
    selection: Literal["explicit", "default"]
    edit_preset: Ref
    brand_kit: Ref | None
    evidence: list[str]
    skills_used: list[SkillRef]
    motion_modules: list[Ref]
    render_profile: Literal["dom-2d", "webgl-light", "webgl-heavy"]
    inputs_manifest: str
    events: str
    overrides: dict[str, Any]
    override_reason: str
    effective: dict[str, Any]
    field_provenance: dict[str, str]
    discarded: dict[str, list[Discarded]]
    locked_params: list[str]


def pointer(key):
    return "/" + str(key).replace("~", "~0").replace("/", "~1")


def check(kind, value, base=""):
    try:
        return TypeAdapter(kind).validate_python(value, strict=True)
    except ValidationError as error:
        issue = error.errors()[0]
        path = base + "".join(map(pointer, issue["loc"]))
        raise ValueError(f"{path}: {issue['msg']}") from None


def asset(root: Path, name: str):
    path = root / name
    if (
        not name
        or PureWindowsPath(name).anchor
        or any(x in ("", ".", "..") for x in name.split("/"))
        or "\\" in name
        or ":" in name
        or not path.resolve().is_relative_to(root.resolve())
    ):
        raise ValueError("caminho fora da biblioteca")
    return path


def params(data, root, base="/engine_params", partial=False):
    if not partial:
        for key in REQUIRED:
            if key not in data:
                raise ValueError(f"{base}/{key}: obrigatório")
    for key, block in data.items():
        path = base + pointer(key)
        if key == "effects":
            check(list[Label], block, path)
            continue
        model = BLOCKS.get(key)
        if not model:
            raise ValueError(f"{path}: bloco desconhecido")
        check(dict, block, path)
        if issubclass(model, Feature) and block.get("enabled") is False:
            check(Feature, block, path)
            continue
        if partial:
            for name, value in block.items():
                field = model.model_fields.get(name)
                if not field:
                    raise ValueError(path + pointer(name) + ": campo desconhecido")
                check(field.rebuild_annotation(), value, path + pointer(name))
        else:
            check(model, block, path)
        if key == "identity":
            for name in ("logo", "watermark"):
                if block.get(name):
                    try:
                        asset(root, block[name])
                    except ValueError as e:
                        raise ValueError(path + pointer(name) + ": " + str(e)) from None
    if partial:
        return
    c = data["camera"]
    if (
        c["duration_s"] < c["min_duration_s"]
        or min(c["scale_from"], c["scale_peak"]) < c["min_scale"]
    ):
        raise ValueError(base + "/camera: escala ou duração incoerente")
    x, y, r, b = data["qa"]["safe_box"]
    if not (x < r <= data["canvas"]["width"] and y < b <= data["canvas"]["height"]):
        raise ValueError(base + "/qa/safe_box: fora da tela")
    for key, low, high in [
        ("broll", "min_s", "max_s"),
        ("split", "min_s", "recommended_max_s"),
        ("caption", "min_size_px", "size_px"),
    ]:
        block = data.get(key, {})
        if block.get("enabled") and block[low] > block[high]:
            raise ValueError(f"{base}/{key}/{low}: intervalo incoerente")
    if data.get("split", {}).get("enabled"):
        a, b, c = data["split"]["feather"]
        if not a < b < c:
            raise ValueError(base + "/split/feather: ordem inválida")
    for i, (start, end) in enumerate(data["qa"].get("intentional_silences", [])):
        if end <= start:
            raise ValueError(f"{base}/qa/intentional_silences/{i}: intervalo inválido")


def leaves(obj, prefix=""):
    for key, value in obj.items():
        path = prefix + pointer(key)
        if isinstance(value, dict):
            yield from leaves(value, path)
        else:
            yield path, value


def validate(doc, root):
    if type(doc.get("schema_version")) is not int:
        raise ValueError("/schema_version: inteiro obrigatório")
    if doc.get("type") == "Brand-Kit":
        kit = check(BrandKit, doc)
        try:
            params({"identity": kit.identity_tokens}, root, "/identity_tokens", True)
        except ValueError as exc:
            raise ValueError(
                str(exc).replace("/identity_tokens/identity/", "/identity_tokens/")
            ) from None
        for category, patch in kit.editorial_defaults.items():
            path = "/editorial_defaults/" + category
            if "identity" in patch:
                raise ValueError(path + "/identity: reservado a identity_tokens")
            params(patch, root, path, True)
    else:
        preset = check(EditPreset, doc)
        params(preset.engine_params, root)
        paths = dict(leaves(preset.engine_params))
        for i, lock in enumerate(preset.locked_params):
            if (
                not lock
                or lock.split("/")[1:2] == ["identity"]
                or not any(p == lock or p.startswith(lock + "/") for p in paths)
            ):
                raise ValueError(f"/locked_params/{i}: trava inválida")
    return doc
