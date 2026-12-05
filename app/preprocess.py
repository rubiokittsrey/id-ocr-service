"""decode, orient, resize, and measure capture quality. pure image functions."""

from __future__ import annotations

import io

import cv2
import numpy as np
from PIL import Image, ImageOps

from .config import Settings
from .schemas import Quality


class DecodeError(ValueError):
    """the upload is not a decodable image."""


def decode_image(data: bytes) -> np.ndarray:
    """decode to BGR, honouring EXIF orientation.

    pillow, not cv2.imdecode: opencv ignores the EXIF tag, and iOS uploads are
    routinely rotated.
    """
    try:
        with Image.open(io.BytesIO(data)) as img:
            img = ImageOps.exif_transpose(img)
            arr = np.array(img.convert("RGB"))
    except Exception as exc:
        raise DecodeError(f"could not decode image: {exc}") from exc

    if arr.size == 0:
        raise DecodeError("decoded image is empty")

    return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)


def normalise_size(img: np.ndarray, settings: Settings) -> np.ndarray:
    """clamp the long edge into [min_long_edge, max_long_edge].

    downscaling caps cost on 12 MP photos; upscaling helps small print, which
    wants ~20px of text height.
    """
    h, w = img.shape[:2]
    long_edge = max(h, w)
    if long_edge == 0:
        raise DecodeError("image has a zero dimension")

    if long_edge > settings.max_long_edge:
        scale = settings.max_long_edge / long_edge
        interp = cv2.INTER_AREA
    elif long_edge < settings.min_long_edge:
        scale = settings.min_long_edge / long_edge
        interp = cv2.INTER_CUBIC
    else:
        return img

    new_w = max(1, round(w * scale))
    new_h = max(1, round(h * scale))
    return cv2.resize(img, (new_w, new_h), interpolation=interp)


def downscale_for_measurement(img: np.ndarray, settings: Settings) -> np.ndarray:
    """downscale-only clamp, for the quality metrics.

    upscaling invents glare (cubic overshoot) and fakes blur (smoothing), so a
    low-res camera would be penalised for the server's own resampling.
    """
    h, w = img.shape[:2]
    long_edge = max(h, w)
    if long_edge == 0:
        raise DecodeError("image has a zero dimension")
    if long_edge <= settings.max_long_edge:
        return img

    scale = settings.max_long_edge / long_edge
    return cv2.resize(
        img,
        (max(1, round(w * scale)), max(1, round(h * scale))),
        interpolation=cv2.INTER_AREA,
    )


# saturated at or above this. clean whites sit near it, so stricter measures jpeg noise.
_SATURATION_LEVEL = 250

# erosion kernel, as a fraction of the long edge so it's resolution-independent
_GLARE_KERNEL_FRACTION = 0.02


def measure_quality(img: np.ndarray, settings: Settings) -> Quality:
    """blur (laplacian variance) and glare (eroded saturated area), on greyscale.

    eroding drops the texture-threaded pale background and keeps solid
    highlights. featureless white still reads as glare. see docs/HOW-IT-WORKS.md.
    """
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())

    saturated = (gray >= _SATURATION_LEVEL).astype(np.uint8)
    size = max(3, round(max(gray.shape) * _GLARE_KERNEL_FRACTION) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    glare = float(cv2.erode(saturated, kernel).mean())

    reasons: list[str] = []
    if blur < settings.blur_threshold:
        reasons.append("image_too_blurry")
    if glare > settings.glare_threshold:
        reasons.append("too_much_glare")

    h, w = img.shape[:2]
    return Quality(
        blur_score=round(blur, 2),
        glare_ratio=round(glare, 5),
        saturated_ratio=round(float(saturated.mean()), 5),
        width=w,
        height=h,
        passed=not reasons,
        reasons=reasons,
    )
