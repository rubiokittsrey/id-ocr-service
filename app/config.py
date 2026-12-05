"""env-driven settings (OCR_ prefix). reference: docs/SETUP.md."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OCR_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # shared secret for /v1/*. no end-user auth lives here.
    service_token: str = "change-me"

    max_upload_bytes: int = 8 * 1024 * 1024

    # keep this * OMP_NUM_THREADS at or below the core count
    max_concurrent_inferences: int = 2

    # long-edge clamp before OCR
    max_long_edge: int = 2000
    min_long_edge: int = 1200

    text_score_threshold: float = 0.30

    # quality gates, checked before OCR. provisional: set them with calibrate.py
    blur_threshold: float = 100.0
    # concentrated glare, not brightness. clean pale card 0.033, glare-hit 0.153 (n=2)
    glare_threshold: float = 0.10

    # fields below this are flagged for review
    review_confidence_threshold: float = 0.85

    # dev only. set [] once a backend fronts the service.
    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]


@lru_cache
def get_settings() -> Settings:
    """cached, so Depends(get_settings) doesn't re-read the env."""
    return Settings()
