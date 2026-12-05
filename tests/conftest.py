from __future__ import annotations

import os
from pathlib import Path

import pytest

# before the cached Settings are first built
os.environ.setdefault("OCR_SERVICE_TOKEN", "test-secret")

from app.config import Settings, get_settings
from app.engine import OcrEngine

# test against code defaults, never a local .env
Settings.model_config["env_file"] = None

SAMPLES = Path(__file__).resolve().parent.parent / "samples"


@pytest.fixture(scope="session")
def settings():
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture(scope="session")
def engine(settings):
    """one engine per session; construction takes 1–2 s."""
    instance = OcrEngine(settings)
    instance.warmup()
    return instance


@pytest.fixture(scope="session")
def sample():
    def _load(name: str) -> bytes:
        path = SAMPLES / name
        if not path.exists():
            pytest.skip(f"{name} missing — run python samples/make_samples.py")
        return path.read_bytes()

    return _load
