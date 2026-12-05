"""routes, lifespan, and threadpool dispatch.

two rules: inference never runs on the event loop (run_in_threadpool, or one
scan blocks every request), and models load once in lifespan (1–2 s each).
"""

from __future__ import annotations

import base64
import binascii
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware

from .config import Settings, get_settings
from .documents import (
    DEFAULT_DOCUMENT_ID,
    DOCUMENTS,
    DocumentSpec,
    document_ids,
    get_document,
)
from .engine import OcrEngine
from .extract import extract_fields, merge_qr_fields
from .preprocess import (
    DecodeError,
    decode_image,
    downscale_for_measurement,
    measure_quality,
    normalise_size,
)
from .qr import QrRead, read_philsys_qr
from .schemas import (
    Base64ScanRequest,
    DocumentCatalog,
    DocumentFieldInfo,
    DocumentTypeInfo,
    ExtractedField,
    HealthResponse,
    Quality,
    ScanResponse,
    TextBlock,
)

_engine: OcrEngine | None = None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    global _engine
    engine = OcrEngine(get_settings())
    # cpu-bound, so off the loop too
    await run_in_threadpool(engine.warmup)
    _engine = engine
    yield
    _engine = None


app = FastAPI(
    title="ID OCR Service",
    version="1.0.0",
    summary="Image in, structured fields out.",
    lifespan=lifespan,
)

# for browsers calling directly (dev). behind a backend, set OCR_CORS_ORIGINS=[].
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["X-Service-Token", "Content-Type"],
)


def require_service_token(
    settings: Annotated[Settings, Depends(get_settings)],
    x_service_token: Annotated[str | None, Header()] = None,
) -> None:
    """shared-secret check. no cookies or sessions, so any client can call it."""
    if x_service_token is None or not secrets.compare_digest(
        x_service_token, settings.service_token
    ):
        raise HTTPException(status_code=401, detail="invalid service token")


def get_engine() -> OcrEngine:
    if _engine is None:
        raise HTTPException(status_code=503, detail="models are still loading")
    return _engine


def _process(
    data: bytes,
    document: DocumentSpec,
    engine: OcrEngine,
    settings: Settings,
    back: bytes | None = None,
) -> ScanResponse:
    """the whole pipeline, sync and HTTP-free.

    two-sided types merge into one field map. a missing or rejected back blanks
    its own fields; it never rejects the front.
    """
    timings: dict[str, float] = {}

    started = time.perf_counter()
    decoded = decode_image(data)
    image = normalise_size(decoded, settings)
    timings["preprocess"] = round((time.perf_counter() - started) * 1000, 1)

    started = time.perf_counter()
    # measured on a never-upscaled copy; see downscale_for_measurement
    quality = measure_quality(downscale_for_measurement(decoded, settings), settings)
    timings["quality"] = round((time.perf_counter() - started) * 1000, 1)

    # gate before OCR: a retake is cheaper than a confident misread
    if not quality.passed:
        return ScanResponse(
            status="rejected",
            quality=quality,
            document_type=document.id,
            document_label=document.label,
            timing_ms=timings,
        )

    started = time.perf_counter()
    blocks = engine.run(image)
    timings["ocr"] = round((time.perf_counter() - started) * 1000, 1)

    started = time.perf_counter()
    extracted = extract_fields(blocks, document, side="front")
    timings["extract"] = round((time.perf_counter() - started) * 1000, 1)

    fields = dict(extracted.fields)
    notes = list(extracted.notes)
    back_blocks: list[TextBlock] = []
    back_quality: Quality | None = None

    if document.has_back:
        if back is None:
            fields.update(_back_not_captured(document))
        else:
            back_read = _read_back(back, document, engine, settings, timings)
            fields.update(back_read.fields)
            notes.extend(back_read.notes)
            back_quality, back_blocks = back_read.quality, back_read.blocks
            # after both faces merge: the QR is on the back but covers front fields
            if back_read.qr is not None:
                notes.extend(merge_qr_fields(fields, back_read.qr, document))

    for name, field in fields.items():
        field.side = document.side_of(name)

    # canonical order, then anything undeclared, so nothing is dropped
    ordered = {
        spec.name: fields[spec.name]
        for spec in document.ordered_fields()
        if spec.name in fields
    }
    ordered.update({name: field for name, field in fields.items() if name not in ordered})
    fields = ordered

    return ScanResponse(
        status="ok",
        quality=quality,
        back_quality=back_quality,
        blocks=blocks,
        back_blocks=back_blocks,
        fields=fields,
        document_type=document.id,
        document_label=document.label,
        layout=extracted.layout,
        notes=notes,
        timing_ms=timings,
    )


def _back_not_captured(document: DocumentSpec) -> dict[str, ExtractedField]:
    """empty back fields, so every declared field is always in the response."""
    return {
        spec.name: ExtractedField(
            value=None,
            confidence=0.0,
            source="ocr",
            warning="the back of the card was not captured",
            side="back",
        )
        for spec in document.back_fields
    }


@dataclass
class _BackRead:
    """what the back capture yielded."""

    quality: Quality
    blocks: list[TextBlock]
    fields: dict[str, ExtractedField]
    notes: list[str]
    # none if the type has no QR, or the capture was rejected
    qr: QrRead | None = None


def _read_back(
    data: bytes,
    document: DocumentSpec,
    engine: OcrEngine,
    settings: Settings,
    timings: dict[str, float],
) -> _BackRead:
    """the pipeline again, for the back. a failed gate here is a note, not a rejection."""
    started = time.perf_counter()
    decoded = decode_image(data)
    image = normalise_size(decoded, settings)
    quality = measure_quality(downscale_for_measurement(decoded, settings), settings)
    timings["preprocess_back"] = round((time.perf_counter() - started) * 1000, 1)

    if not quality.passed:
        blank = _back_not_captured(document)
        for field in blank.values():
            field.warning = "the back capture could not be read"
        return _BackRead(quality, [], blank, ["back_image_rejected"])

    started = time.perf_counter()
    blocks = engine.run(image)
    timings["ocr_back"] = round((time.perf_counter() - started) * 1000, 1)

    # one field map indexes both sides, so ids must not collide
    for block in blocks:
        block.id = f"back-{block.id}"

    qr = None
    if document.has_qr:
        started = time.perf_counter()
        # small copy first, full resolution as the fallback
        qr = read_philsys_qr(image, decoded)
        timings["qr"] = round((time.perf_counter() - started) * 1000, 1)

    extracted = extract_fields(blocks, document, side="back")
    return _BackRead(quality, blocks, dict(extracted.fields), extracted.notes, qr)


def _resolve_document(document_type: str | None) -> DocumentSpec:
    """unknown types are a 400, never a silent fallback to generic."""
    document = get_document(document_type)
    if document is None:
        raise HTTPException(
            status_code=400,
            detail=f"unknown document_type; expected one of {document_ids()}",
        )
    return document


async def _run(
    data: bytes,
    document_type: str | None,
    settings: Settings,
    back: bytes | None = None,
) -> ScanResponse:
    if not data:
        raise HTTPException(status_code=400, detail="empty upload")
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="image too large")

    document = _resolve_document(document_type)

    if back is not None:
        if not document.has_back:
            # refuse rather than silently ignore a client bug
            raise HTTPException(
                status_code=400,
                detail=f"{document.id} is captured front-only; no back is read",
            )
        if len(back) > settings.max_upload_bytes:
            raise HTTPException(status_code=413, detail="back image too large")
        if not back:
            back = None

    engine = get_engine()
    try:
        return await run_in_threadpool(
            _process, data, document, engine, settings, back
        )
    except DecodeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post(
    "/v1/scan",
    response_model=ScanResponse,
    dependencies=[Depends(require_service_token)],
    summary="Scan an ID from a multipart upload",
)
async def scan(
    settings: Annotated[Settings, Depends(get_settings)],
    file: Annotated[UploadFile, File()],
    document_type: Annotated[str, Form()] = DEFAULT_DOCUMENT_ID,
    file_back: Annotated[UploadFile | None, File()] = None,
) -> ScanResponse:
    data = await file.read()
    back = await file_back.read() if file_back is not None else None
    return await _run(data, document_type, settings, back or None)


@app.post(
    "/v1/scan/base64",
    response_model=ScanResponse,
    dependencies=[Depends(require_service_token)],
    summary="Scan an ID from canvas toDataURL() output",
)
async def scan_base64(
    payload: Base64ScanRequest,
    settings: Annotated[Settings, Depends(get_settings)],
) -> ScanResponse:
    data = _decode_base64(payload.image)
    back = _decode_base64(payload.image_back) if payload.image_back else None
    return await _run(data, payload.document_type, settings, back)


def _decode_base64(raw: str) -> bytes:
    if raw.startswith("data:"):
        _, _, raw = raw.partition(",")
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="image is not valid base64") from exc


@app.get(
    "/v1/document-types",
    response_model=DocumentCatalog,
    dependencies=[Depends(require_service_token)],
    summary="The ID types this service can read, and the fields each carries",
)
async def document_types() -> DocumentCatalog:
    """fields come in canonical order; render them in the order given."""
    return DocumentCatalog(
        default_id=DEFAULT_DOCUMENT_ID,
        document_types=[
            DocumentTypeInfo(
                id=doc.id,
                label=doc.label,
                description=doc.description,
                guidance=doc.guidance,
                has_back=doc.has_back,
                back_guidance=doc.back_guidance,
                back_caption=doc.back_caption,
                fields=[
                    DocumentFieldInfo(
                        name=spec.name,
                        label=spec.label,
                        required=spec.required,
                        hint=spec.hint,
                        side=doc.side_of(spec.name),
                    )
                    for spec in doc.ordered_fields()
                ],
            )
            for doc in DOCUMENTS
        ],
    )


@app.get("/healthz", response_model=HealthResponse, summary="Liveness")
async def healthz() -> HealthResponse:
    return HealthResponse(status="alive")


@app.get("/readyz", response_model=HealthResponse, summary="Readiness")
async def readyz() -> HealthResponse:
    if _engine is None:
        raise HTTPException(status_code=503, detail="models are still loading")
    return HealthResponse(status="ready")
