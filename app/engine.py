"""the only module that imports rapidocr, so an upgrade touches one file.

note: rapidocr v3 returns an object (.boxes/.txts/.scores), not the triples
unpacked below.
"""

from __future__ import annotations

import threading

import numpy as np
from rapidocr_onnxruntime import RapidOCR

from .config import Settings
from .schemas import Box, TextBlock

# same-band blocks count as one line, so detection jitter doesn't interleave them
_LINE_BAND = 0.02


class OcrEngine:
    """owns the model for the process lifetime.

    the semaphore caps inferences in flight; OMP_NUM_THREADS caps threads per
    inference. unbounded, they thrash.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._engine = RapidOCR()
        self._semaphore = threading.Semaphore(settings.max_concurrent_inferences)

    def warmup(self) -> None:
        """one inference so the first real request skips graph init."""
        blank = np.full((64, 256, 3), 255, dtype=np.uint8)
        with self._semaphore:
            self._engine(blank)

    def run(self, img: np.ndarray) -> list[TextBlock]:
        """blocks in reading order, geometry normalised to 0–1."""
        height, width = img.shape[:2]

        with self._semaphore:
            result, _elapse = self._engine(img)

        raw: list[tuple[list[tuple[float, float]], str, float]] = []
        for polygon, text, score in result or []:
            score = float(score)
            if score < self._settings.text_score_threshold:
                continue
            text = str(text).strip()
            if not text:
                continue
            raw.append((_normalise_polygon(polygon, width, height), text, score))

        blocks = [
            TextBlock(id="", text=text, score=round(score, 4), box=_box_from(polygon))
            for polygon, text, score in raw
        ]

        blocks.sort(key=lambda b: (round(b.box.y / _LINE_BAND), b.box.x))

        for index, block in enumerate(blocks):
            block.id = f"b{index}"

        return blocks


def _normalise_polygon(
    polygon: object, width: int, height: int
) -> list[tuple[float, float]]:
    """pixel corners to 0–1, clamped to the image."""
    points = np.asarray(polygon, dtype=np.float64).reshape(-1, 2)
    normalised: list[tuple[float, float]] = []
    for px, py in points:
        nx = min(max(float(px) / width, 0.0), 1.0)
        ny = min(max(float(py) / height, 0.0), 1.0)
        normalised.append((round(nx, 6), round(ny, 6)))
    return normalised


def _box_from(polygon: list[tuple[float, float]]) -> Box:
    xs = [p[0] for p in polygon]
    ys = [p[1] for p in polygon]
    x, y = min(xs), min(ys)
    return Box(
        x=round(x, 6),
        y=round(y, 6),
        w=round(max(xs) - x, 6),
        h=round(max(ys) - y, 6),
        polygon=polygon,
    )
