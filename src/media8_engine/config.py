from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    port: int = 8780
    api_key: str = ""
    admin_api_key: str = ""
    visual_qa_max_rounds: int = Field(default=2,ge=1,le=2)
    visual_qa_hook_url: str = ""
    visual_qa_hook_token: str = ""
    visual_qa_capture_mode: Literal["full_draft", "direct_checkpoints"] = "direct_checkpoints"

    media8_use_nvenc: bool = True
    media_portaria_mode: Literal["active", "observe", "off"] = "off"
    media_portaria_audio_opus_enabled: bool = False
    media_portaria_audio_policy: Literal["role_based", "opus_all", "off"] | None = None
    media_portaria_env_file: Path | None = None
    media_portaria_min_free_mb: int = Field(default=1024, ge=0)
    media_portaria_cpu_slots: int = Field(default=2, ge=1)
    gpu_lock_default_ttl_sec: int = 1800
    scheduler_acquire_timeout_sec: float = 3600.0
    scheduler_vram_budget_mb: int = 10500
    scheduler_ram_budget_mb: int = 9500
    scheduler_max_ai_heavy: int = 1
    scheduler_max_ai_light: int = 2
    scheduler_max_render_hf: int = 1
    scheduler_max_nvenc_fast: int = 3
    scheduler_max_heavy_streak: int = 5
    scheduler_hf_vram_mb: int = 2000
    scheduler_hf_ram_mb: int = 256
    qa_worker_idle_sec: float = Field(default=8.0, ge=0)
    qa_worker_timeout_sec: float = Field(default=900.0, gt=0)
    qa_cuda_cache_max_mb: int = Field(default=1024, gt=0)
    whisperx_gpu_idle_sec: float = Field(default=5.0, ge=0)
    whisperx_transcription_timeout_sec: float = Field(default=900.0, gt=0)
    scheduler_rea_audio_vram_mb: int = 4500
    scheduler_rea_audio_ram_mb: int = 3500
    scheduler_rea_video_vram_mb: int = 5500
    scheduler_rea_video_ram_mb: int = 6500
    rea_series_wave_size: int = 4
    rea_series_video_workers: int = 2
    rea_series_staged: bool = False
    scheduler_webgl_extra_vram_mb: int = 1500
    scheduler_webgl_extra_ram_mb: int = 2048
    scheduler_webgl_timeout_sec: int = 3600

    # Serviços satélites
    bgr_url: str = "http://host.docker.internal:8765"
    bgr_api_key: str = ""
    whisperx_url: str = "http://host.docker.internal:8770"
    whisperx_api_key: str = ""
    rea_video_url: str = "http://host.docker.internal:8785"
    rea_video_api_key: str = ""
    rea_analyzer_revision: str = "rea-video@0.2.0"
    rea_models_revision: str = "uvr-mdx-inst-hq3-yunet-2023mar"
    hf_studio_url: str = "http://localhost:3010"
    hf_studio_health_url: str | None = None
    hf_renderer_url: str = "http://host.docker.internal:9847"
    hf_renderer_token: str = ""
    downloader_url: str = "http://m8-media-downloader:8790"
    downloader_api_key: str = ""
    downloader_read_timeout_sec: float | None = Field(default=None, gt=0)
    voicebox_url: str = "http://m8-voicebox:17493"
    voicebox_api_key: str = ""
    voicebox_gpu_idle_sec: float = Field(default=15.0, ge=0)
    voicebox_timeout_sec: float = Field(default=1800.0, gt=0)
    scheduler_voicebox_vram_mb: int = Field(default=5500, gt=0)
    scheduler_voicebox_ram_mb: int = Field(default=6000, gt=0)

    # Observador global de GPU e cache de satélites (Plano 030 / Onda 1)
    observer_gpu_url: str = "http://media8-observer:8791/internal/gpu"
    observer_gpu_timeout_sec: float = Field(default=0.3, gt=0)
    observer_gpu_cache_ttl_sec: float = Field(default=1.5, ge=0)
    satellites_cache_ttl_sec: float = Field(default=12.0, ge=0)

    # Biblioteca Central, Overlay Profiles & Voice Envelope (Plano 025)
    library_assets_enabled: bool = True
    library_asset_max_upload_mb: int = Field(default=128, ge=1, le=512)
    overlay_profiles_enabled: bool = True
    voice_envelope_enabled: bool = True

    # Diretórios internos
    m8_studio_data: Path = Path("/data/m8studio")
    jobs_dir: Path = Path("/data/jobs")
    state_dir: Path = Path("/data/state")
    vendor_helpers_dir: Path = Path("/app/vendor_helpers")
    ingest_tmp_dir: Path = Path("/tmp/m8-ingest")
    google_drive_api_key: SecretStr = SecretStr("")
    google_drive_env_file: Path | None = None
    google_drive_page_size: int = Field(default=100, ge=1, le=100)

    # Storage Tiering backend agnóstico ("local-ssd" ou "s3": RustFS / AWS S3 / R2 / B2)
    storage_backend: str = "local-ssd"
    s3_endpoint: str = ""
    s3_region: str = "us-east-1"
    s3_force_path_style: bool = True
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_bucket_warm: str = "m8studio-warm"
    s3_bucket_cold: str = "m8studio-cold"
    warm_cas_key_id: str = "local-v1"
    warm_cas_hmac_key: str = ""
    warm_cas_gc_grace_days: int = Field(default=30, ge=0)
    warm_cas_gc_physical_delete_enabled: bool = False

    log_level: str = "INFO"

    # Rede / Upload LAN / CORS (para media8-engine-client e futura Workstation web)
    cors_origins: str = ""
    max_upload_mb: int = 0  # Optional cap for doc and recipe uploads.

    @property
    def projects_dir(self) -> Path:
        return self.m8_studio_data / "projects"

    @property
    def library_dir(self) -> Path:
        return self.m8_studio_data / "library"

    @property
    def archive_warm_dir(self) -> Path:
        return self.m8_studio_data / "archive-warm"

    @property
    def archive_cold_dir(self) -> Path:
        return self.m8_studio_data / "archive-cold"


@lru_cache
def get_settings() -> Settings:
    return Settings()
