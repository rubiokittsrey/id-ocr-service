"""the philid's QR: plain signed JSON, not encrypted.

    {"DateIssued": ..., "Issuer": "PSA",
     "subject": {"Suffix", "lName", "fName", "mName", "sex", "BF", "DOB", "POB", "PCN"},
     "signature": ..., "alg": "Ed25519"}

exact or nothing, so it outranks OCR. the signature is not verified, so it
proves nothing about the card: it catches print/QR disagreement, never a
consistent fake. only the physical card's payload (v1) is read, not the
ephilid printout's. see docs/HOW-IT-WORKS.md.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any

import numpy as np
import zxingcpp

# payload key -> field name. anything else stays in `raw`.
# "BF" (finger indices) is left out on purpose: biometric, printed nowhere, uncheckable.
_SUBJECT_FIELDS = {
    "lName": "last_name",
    "fName": "given_names",
    "mName": "middle_name",
    "Suffix": "suffix",
    "sex": "sex",
    "DOB": "birthdate",
    "POB": "place_of_birth",
    "PCN": "pcn",
}
_TOP_LEVEL_FIELDS = {"DateIssued": "date_issued"}


@dataclass(frozen=True)
class QrRead:
    """what one back capture's QR yielded.

    `values` are raw and unvalidated: they go through the same validators as the
    print.
    """

    values: dict[str, str] = dataclass_field(default_factory=dict)
    raw: dict[str, Any] = dataclass_field(default_factory=dict)
    # present, not verified
    signed: bool = False
    # note code for the response, when something is off
    note: str | None = None

    @property
    def ok(self) -> bool:
        return bool(self.values)


def read_philsys_qr(*images: np.ndarray) -> QrRead:
    """first philid QR found across `images`, tried in order.

    pass the small copy first, then full resolution: a dense code lost in the
    downscale can still read in the original.
    """
    note: str | None = None
    for image in images:
        text = _decode(image)
        if text is None:
            continue
        read = _parse(text)
        if read.ok:
            return read
        # not a philid payload; keep trying, but keep the first note
        note = note or read.note
    return QrRead(note=note or "qr_not_found")


def _decode(image: np.ndarray) -> str | None:
    """the QR's text, or None. never raises."""
    try:
        results = zxingcpp.read_barcodes(
            image, formats=zxingcpp.BarcodeFormat.QRCode
        )
    except Exception:  # pragma: no cover - defensive; the decoder is C++
        return None
    for result in results:
        if result.text:
            return str(result.text)
    return None


def _parse(text: str) -> QrRead:
    try:
        payload = json.loads(text)
    except ValueError:
        # an ephilid printout, or some other QR
        return QrRead(note="qr_not_philsys")
    if not isinstance(payload, dict):
        return QrRead(note="qr_not_philsys")

    subject = payload.get("subject")
    if not isinstance(subject, dict):
        return QrRead(raw=payload, note="qr_not_philsys")

    values: dict[str, str] = {}
    for key, name in _TOP_LEVEL_FIELDS.items():
        value = _text(payload.get(key))
        if value:
            values[name] = value
    for key, name in _SUBJECT_FIELDS.items():
        value = _text(subject.get(key))
        if value:
            values[name] = value

    if not values:
        return QrRead(raw=payload, note="qr_not_philsys")

    signed = bool(_text(payload.get("signature")))
    return QrRead(
        values=values,
        raw=payload,
        signed=signed,
        # every PSA payload is signed, so a missing signature is worth flagging
        note=None if signed else "qr_payload_unsigned",
    )


def _text(value: Any) -> str:
    """non-strings count as absent."""
    return value.strip() if isinstance(value, str) else ""
