"""philid QR reading, from codes rendered in the test so they can't go stale."""

from __future__ import annotations

import json

import cv2
import numpy as np
import zxingcpp

from app.qr import read_philsys_qr

PAYLOAD = {
    "DateIssued": "2022-11-04",
    "Issuer": "PSA",
    "subject": {
        "Suffix": "JR",
        "lName": "DELA CRUZ",
        "fName": "JUAN ANTONIO",
        "mName": "REYES",
        "sex": "MALE",
        "BF": "[2, 7]",
        "DOB": "1990-03-14",
        "POB": "CITY OF MANILA, METRO MANILA",
        "PCN": "3921440877162085",
    },
    "signature": "c2lnbmF0dXJl" * 7,
    "alg": "Ed25519",
}


def render(text: str, modules_px: int = 6) -> np.ndarray:
    """`text` as a QR on a card-sized field."""
    matrix = np.asarray(
        zxingcpp.write_barcode_to_image(
            zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode)
        )
    )
    code = cv2.resize(
        matrix, None, fx=modules_px, fy=modules_px, interpolation=cv2.INTER_NEAREST
    )
    card = np.full((1010, 1600), 238, np.uint8)
    card[150 : 150 + code.shape[0], 1024 : 1024 + code.shape[1]] = code
    return cv2.cvtColor(card, cv2.COLOR_GRAY2BGR)


def test_the_payload_becomes_this_card_s_field_names():
    read = read_philsys_qr(render(json.dumps(PAYLOAD)))

    assert read.ok
    assert read.values == {
        "date_issued": "2022-11-04",
        "last_name": "DELA CRUZ",
        "given_names": "JUAN ANTONIO",
        "middle_name": "REYES",
        "suffix": "JR",
        "sex": "MALE",
        "birthdate": "1990-03-14",
        "place_of_birth": "CITY OF MANILA, METRO MANILA",
        "pcn": "3921440877162085",
    }


def test_the_best_finger_indices_are_read_and_not_surfaced():
    """biometric, printed nowhere, uncheckable."""
    read = read_philsys_qr(render(json.dumps(PAYLOAD)))

    assert "BF" not in read.values
    assert read.raw["subject"]["BF"] == "[2, 7]"


def test_a_signature_is_noticed_but_not_verified():
    read = read_philsys_qr(render(json.dumps(PAYLOAD)))
    assert read.signed
    assert read.note is None


def test_a_payload_with_no_signature_is_flagged():
    """PSA always signs, so a missing signature means someone else made it."""
    unsigned = json.loads(json.dumps(PAYLOAD))
    del unsigned["signature"]

    read = read_philsys_qr(render(json.dumps(unsigned)))

    assert read.ok
    assert not read.signed
    assert read.note == "qr_payload_unsigned"


def test_a_qr_that_is_not_a_philid_is_not_guessed_at():
    read = read_philsys_qr(render("https://example.gov.ph/verify/1234"))

    assert not read.ok
    assert read.values == {}
    assert read.note == "qr_not_philsys"


def test_a_card_with_no_qr_says_so():
    blank = np.full((1010, 1600, 3), 238, np.uint8)

    read = read_philsys_qr(blank)

    assert not read.ok
    assert read.note == "qr_not_found"


def test_a_code_too_coarse_to_read_is_retried_at_full_resolution():
    """a code lost in the downscale still reads from the full-res capture."""
    full = render(json.dumps(PAYLOAD))
    downscaled = cv2.resize(full, None, fx=0.18, fy=0.18, interpolation=cv2.INTER_AREA)

    assert not read_philsys_qr(downscaled).ok
    assert read_philsys_qr(downscaled, full).ok
