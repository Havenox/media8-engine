from __future__ import annotations

from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, Field


class GpuLockAcquireRequest(BaseModel):
    owner: str = "manual"
    service: str
    operation: str
    ttl_sec: int = Field(default=1800, ge=10, le=7200)
    timeout_sec: float = Field(default=600.0, ge=1.0, le=3600.0)


class GpuLockReleaseRequest(BaseModel):
    lease_id: str


class GpuLockHeartbeatRequest(BaseModel):
    lease_id: str
    ttl_sec: int | None = Field(default=None, ge=10, le=7200)


class TranscribeProjectRequest(BaseModel):
    source_rel: str = "hf/assets/cut.mp4"
    language: str = "pt"
    model: str = "large-v3-turbo"
    diarize: bool = False
    align: bool = True
    align_wave: bool = True


class WordTimingRequest(BaseModel):
    source_rel: str = "hf/assets/cut.mp4"
    transcript_rel: str = "recipe/whisperx.json"


class WaveCutRequest(BaseModel):
    edl_manual: dict[str, Any]
    grade: str | None = None
    limiar: float | None = None
    crf: int = Field(default=18, ge=10, le=30)
    fps: float | None = Field(default=None, gt=0)


class ReaAnalyzeRequest(BaseModel):
    server_path: str | None = None
    project_id: str | None = None
    rel_path: str | None = None
    lang: Literal["en", "zh"] = "en"
    ocr: bool = True
    stems: bool = True
    packaging: bool = True
    refresh: bool = False


class SliceBrollRequest(BaseModel):
    source_rel_or_abs: str
    start: float = Field(ge=0.0)
    duration: float = Field(gt=0)
    output_name: str
    width: int | None = Field(default=None, gt=0)
    fps: float | None = Field(default=None, gt=0)


class CutoutRequest(BaseModel):
    source_rel: str = "hf/assets/cut.mp4"
    start: float = Field(default=0.0, ge=0.0)
    duration: float = Field(default=6.0, gt=0.2, le=60.0)
    output_name: str
    mode: Literal["prompt", "auto", "smart", "points"] = "prompt"
    prompts: list[str] | None = None
    exclude_prompts: list[str] | None = None
    points: list[dict[str, Any]] | None = None
    profile: Literal["webm-alpha", "prores4444"] = "webm-alpha"
    feather_px: float | None = Field(default=None, ge=0)
    morph_close_px: int | None = Field(default=None, ge=0, le=31)
    fill_holes_max_area: int | None = Field(default=None, ge=0, le=50000)


class SceneCompileRequest(BaseModel):
    spec: dict[str, Any]
    force_unlocked_only: bool = True


class RenderRequest(BaseModel):
    visual_qa_mode: Literal["review","autopilot"] = "review"
    autopilot_authorized: bool = False
    authorization_note: str | None = Field(default=None, max_length=4000)
    quality: Literal["draft", "standard", "delivery", "high"] = "delivery"
    fps: float | None = Field(default=None, gt=0)
    gpu: bool = True
    output_name: str = "final.mp4"
    soundtrack_path: str | None = None
    retain_intermediate: bool = False
    run_qa: bool = True


class QaRequest(BaseModel):
    video_rel: str = "renders/final.mp4"
    fps: float = Field(default=3.0, ge=0.5, le=10.0)
    ajustar_volume: bool | None = None


class StorageTransitionRequest(BaseModel):
    target_tier: Literal["HOT", "WARM", "COLD"]
    keep_renders_in_cold: bool = True


class PurgeTotalRequest(BaseModel):
    confirm: bool = False
    confirm_slug: str = ""


class IngestUrlRequest(BaseModel):
    url: str = Field(..., min_length=4)
    intent: Literal["inspect", "return", "rea_analyze", "save_inbox", "save_reference", "save_asset"] = "inspect"
    project_id: str | None = None
    target_name: str | None = None
    subdir: str = ""
    overwrite: bool = False
    lang: Literal["en", "zh"] = "en"
    ocr: bool = True
    stems: bool = True
    packaging: bool = True
    refresh: bool = False
    max_height: int | None = Field(default=None, ge=240, le=2160)
    normalize_h264: bool = True
    normalize: Literal["auto", "off"] = "auto"
    ref_resolution: Literal["720p", "1080p"] = "720p"
    max_resolution: Literal["480p", "720p", "1080p", "4k", "2160p", "source"] | None = Field(
        default=None, validation_alias=AliasChoices("max_resolution", "resolution"),
    )
    normalize_mode: Literal["fast", "light", "edit", "archive", "raw", "project"] | None = Field(
        default=None, validation_alias=AliasChoices("normalize_mode", "mode"),
    )
    prepare_broll: bool = True


class BrandKitCreateRequest(BaseModel):
    id: str = Field(..., min_length=2, max_length=63)
    name: str = Field(..., min_length=2)
    inherits: str | None = None
    aspect: Literal["9:16", "16:9", "1:1"] = "9:16"
    colors: dict[str, Any] = Field(default_factory=dict)
    fonts: dict[str, Any] = Field(default_factory=dict)
    rules: dict[str, Any] = Field(default_factory=dict)
    grade_preset: str = "natural"
    third_party_voice: dict[str, Any] | None = None
    voice: dict[str, Any] | None = None
    editorial_directives: list[str] = Field(default_factory=list)
    avoid_rules: list[str] = Field(default_factory=list)
    reference_sources: list[dict[str, Any]] = Field(default_factory=list)
    source_project: str | None = None
    reason: str = "Criação inicial via briefing/referência"
    overwrite: bool = False


class BrandKitEvolveRequest(BaseModel):
    name: str | None = None
    colors: dict[str, Any] = Field(default_factory=dict)
    fonts: dict[str, Any] = Field(default_factory=dict)
    rules: dict[str, Any] = Field(default_factory=dict)
    grade_preset: str | None = None
    third_party_voice: dict[str, Any] | None = None
    voice: dict[str, Any] | None = None
    add_editorial_directives: list[str] = Field(default_factory=list)
    add_avoid_rules: list[str] = Field(default_factory=list)
    add_reference_sources: list[dict[str, Any]] = Field(default_factory=list)
    source_project: str | None = None
    reason: str = "Evolução incremental por revisão"
    allow_base_edit: bool = False


class ProjectFeedbackRequest(BaseModel):
    note: str = Field(..., min_length=2)
    scope: Literal["project", "brand_kit", "house"] = "project"
    rule_patch: dict[str, Any] = Field(default_factory=dict)
    add_editorial_directives: list[str] = Field(default_factory=list)
    add_avoid_rules: list[str] = Field(default_factory=list)
    apply_override: bool = True
    promote_to_brand_kit: str | None = None
    allow_base_edit: bool = False
