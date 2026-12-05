"""end-to-end pipeline tests, through _process; no HTTP client needed."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image, ImageOps

from app.documents import DRIVERS_LICENSE, GENERIC, PHILHEALTH, PHILSYS
from app.main import _process
from app.preprocess import (
    DecodeError,
    decode_image,
    downscale_for_measurement,
    measure_quality,
    normalise_size,
)


def test_good_capture_passes_and_extracts(engine, settings, sample):
    result = _process(sample("good.jpg"), GENERIC, engine, settings)

    assert result.status == "ok"
    assert result.quality.passed
    assert result.blocks

    fields = result.fields
    assert fields["surname"].value == "DELA CRUZ"
    assert fields["birthdate"].value == "1990-03-14"
    assert fields["expiry"].value == "2030-03-14"
    assert fields["sex"].value == "M"
    assert fields["id_number"].value == "1234-5678-9012"


def test_blurry_capture_is_rejected_before_ocr(engine, settings, sample):
    result = _process(sample("blurry.jpg"), GENERIC, engine, settings)

    assert result.status == "rejected"
    assert result.quality.reasons == ["image_too_blurry"]
    # gated before OCR, so nothing was recognised
    assert result.blocks == []
    assert "ocr" not in result.timing_ms


def test_glare_capture_is_rejected(engine, settings, sample):
    result = _process(sample("glare.jpg"), GENERIC, engine, settings)

    assert result.status == "rejected"
    assert "too_much_glare" in result.quality.reasons


def test_exif_rotated_capture_extracts_correctly(engine, settings, sample):
    """an iphone photo stored sideways reads like an upright one."""
    upright = _process(sample("good.jpg"), GENERIC, engine, settings)
    rotated = _process(sample("rotated.jpg"), GENERIC, engine, settings)

    assert rotated.status == "ok"
    assert rotated.quality.width == upright.quality.width
    assert rotated.quality.height == upright.quality.height
    assert rotated.fields["surname"].value == "DELA CRUZ"
    assert rotated.fields["birthdate"].value == "1990-03-14"


def test_mrz_capture_is_parsed_as_td3(engine, settings, sample):
    result = _process(sample("mrz.jpg"), GENERIC, engine, settings)

    assert result.status == "ok"
    # `layout` is how values were read, not the declared type
    assert result.document_type == "generic"
    assert result.layout == "mrz_td3"

    fields = result.fields
    assert fields["surname"].source == "mrz"
    assert fields["surname"].value == "DELA CRUZ"
    assert fields["given_names"].value == "JUAN ANTONIO"
    assert fields["birthdate"].value == "1990-03-14"
    assert fields["nationality"].value == "PHL"


def test_declared_type_bounds_the_fields_that_come_back(engine, settings, sample):
    """the declared type's fields, and no others."""
    result = _process(sample("good.jpg"), PHILHEALTH, engine, settings)

    assert result.status == "ok"
    assert result.document_type == "philhealth"
    assert list(result.fields) == [f.name for f in PHILHEALTH.ordered_fields()]
    # generic fields are absent even though they're on the image
    assert "surname" not in result.fields
    assert "expiry" not in result.fields


def test_marker_check_flags_a_card_that_is_not_the_declared_type(
    engine, settings, sample
):
    """good.jpg is a generic card, so it carries no PhilHealth wording."""
    result = _process(sample("good.jpg"), PHILHEALTH, engine, settings)

    assert "document_marker_missing" in result.notes
    # advisory: the scan still succeeds
    assert result.status == "ok"


def test_mrz_is_not_hunted_for_on_a_type_that_has_none(engine, settings, sample):
    result = _process(sample("mrz.jpg"), PHILHEALTH, engine, settings)

    assert result.layout == "labels"
    assert all(field.source != "mrz" for field in result.fields.values())


def test_philhealth_capture_reads_its_own_fields(engine, settings, sample):
    result = _process(sample("philhealth.jpg"), PHILHEALTH, engine, settings)

    assert result.status == "ok"
    assert result.document_type == "philhealth"
    # the card's own wording is found, so no type note
    assert result.notes == []
    # no labels, so this is the stacked strategy
    assert result.layout == "stacked"

    fields = result.fields
    assert fields["philhealth_pin"].value == "18-201579227-3"
    assert fields["birthdate"].value == "2001-05-10"
    assert fields["sex"].value == "M"
    # both lines of the wrapped address are kept
    assert "SURIGAO" in fields["address"].value
    assert "8403" in fields["address"].value


def test_philhealth_card_read_as_generic_finds_almost_nothing(
    engine, settings, sample
):
    """why the type is declared: generic anchors don't fit this card."""
    result = _process(sample("philhealth.jpg"), GENERIC, engine, settings)

    assert result.fields["surname"].value is None
    assert result.fields["given_names"].value is None


def test_all_coordinates_are_normalised(engine, settings, sample):
    result = _process(sample("good.jpg"), GENERIC, engine, settings)

    for block in result.blocks:
        box = block.box
        assert 0.0 <= box.x <= 1.0
        assert 0.0 <= box.y <= 1.0
        assert 0.0 <= box.x + box.w <= 1.0 + 1e-6
        assert 0.0 <= box.y + box.h <= 1.0 + 1e-6
        assert len(box.polygon) == 4
        for px, py in box.polygon:
            assert 0.0 <= px <= 1.0
            assert 0.0 <= py <= 1.0


def test_block_ids_are_unique_and_referenced_by_fields(engine, settings, sample):
    result = _process(sample("good.jpg"), GENERIC, engine, settings)

    ids = [b.id for b in result.blocks]
    assert len(ids) == len(set(ids))

    known = set(ids)
    for field in result.fields.values():
        # these drive the review overlay
        assert set(field.block_ids) <= known
        if field.label_block_id is not None:
            assert field.label_block_id in known


def test_blocks_are_in_reading_order(engine, settings, sample):
    result = _process(sample("good.jpg"), GENERIC, engine, settings)
    texts = [b.text for b in result.blocks]
    assert texts.index("Surname") < texts.index("Address")


def test_undecodable_upload_raises_decode_error():
    with pytest.raises(DecodeError):
        decode_image(b"this is not an image")


def test_normalise_size_clamps_long_edge(settings):
    huge = np.zeros((3000, 4000, 3), np.uint8)
    tiny = np.zeros((150, 200, 3), np.uint8)

    assert max(normalise_size(huge, settings).shape[:2]) == settings.max_long_edge
    assert max(normalise_size(tiny, settings).shape[:2]) == settings.min_long_edge


def _pale_card() -> np.ndarray:
    """an evenly bright, textured pale card: saturated nearly everywhere, no hotspot."""
    import cv2

    card = np.full((1000, 1600, 3), 253, np.uint8)
    for y in range(0, 1000, 9):
        cv2.line(card, (0, y), (1600, y), (228, 231, 226), 1)
    for y in range(80, 950, 70):
        cv2.putText(
            card, "SURNAME DELA CRUZ", (60, y), cv2.FONT_HERSHEY_SIMPLEX, 1.1,
            (20, 20, 20), 3,
        )
    return card


def test_evenly_bright_pale_card_is_not_treated_as_glare(settings):
    """most IDs are pale; counting bright pixels would reject them all."""
    quality = measure_quality(_pale_card(), settings)

    # saturated nearly everywhere, none of it concentrated
    assert quality.saturated_ratio > 0.5
    assert quality.glare_ratio < settings.glare_threshold
    assert "too_much_glare" not in quality.reasons


def test_a_concentrated_highlight_is_treated_as_glare(settings):
    import cv2

    card = _pale_card()
    # a solid specular blob
    cv2.circle(card, (800, 500), 260, (255, 255, 255), -1)

    quality = measure_quality(card, settings)
    assert quality.glare_ratio > settings.glare_threshold
    assert "too_much_glare" in quality.reasons


def test_upscaling_does_not_invent_glare_or_suppress_sharpness(settings, sample):
    """a low-res capture isn't penalised for the server's own upscale."""
    import cv2

    full = decode_image(sample("good.jpg"))
    height = round(full.shape[0] * 640 / full.shape[1])
    small = cv2.resize(full, (640, height), interpolation=cv2.INTER_AREA)

    upscaled = measure_quality(normalise_size(small, settings), settings)
    measured = measure_quality(downscale_for_measurement(small, settings), settings)

    # cubic overshoot invents saturated pixels...
    assert upscaled.saturated_ratio > 0.004
    assert measured.saturated_ratio == 0.0
    # ...and the same smoothing makes a sharp frame look far blurrier.
    assert measured.blur_score > upscaled.blur_score * 5
    assert measured.passed


def test_downscale_for_measurement_never_upscales(settings):
    tiny = np.zeros((150, 200, 3), np.uint8)
    huge = np.zeros((3000, 4000, 3), np.uint8)

    assert downscale_for_measurement(tiny, settings).shape[:2] == (150, 200)
    # large captures are still clamped
    clamped = downscale_for_measurement(huge, settings)
    assert max(clamped.shape[:2]) == settings.max_long_edge


def test_decode_applies_exif_transpose(sample):
    """the reason for pillow: cv2.imdecode ignores this tag."""
    import io

    data = sample("rotated.jpg")
    decoded = decode_image(data)

    with Image.open(io.BytesIO(data)) as img:
        assert img.getexif().get(274) == 6  # stored sideways
        upright = ImageOps.exif_transpose(img)
        assert decoded.shape[:2] == (upright.height, upright.width)


def test_drivers_license_capture_reads_its_own_fields(engine, settings, sample):
    result = _process(sample("drivers_license.jpg"), DRIVERS_LICENSE, engine, settings)

    assert result.status == "ok"
    assert result.document_type == "drivers_license"
    # the card's own wording is found, so no type note
    assert result.notes == []
    # labelled throughout: no stack, no MRZ
    assert result.layout == "labels"

    fields = result.fields
    # OCR may run the given names together; the split is a guess anyway
    assert fields["last_name"].value.replace(" ", "") == "DELACRUZ"
    given = f"{fields['first_name'].value}{fields['middle_name'].value or ''}"
    assert given.replace(" ", "") == "JUANANTONIOREYES"
    assert fields["nationality"].value == "PHL"
    assert fields["sex"].value == "M"
    assert fields["birthdate"].value == "1990-03-14"
    assert fields["license_no"].value == "N02-24-123456"
    assert fields["expiry"].value == "2028-03-14"
    assert fields["agency_code"].value == "N02"
    assert fields["blood_type"].value == "O+"
    assert fields["dl_codes"].value == "A,A1,B,B1,B2"
    assert fields["conditions"].value == "NONE"
    assert fields["weight_kg"].value == "68"
    assert fields["height_cm"].value == "172"


def test_drivers_license_address_survives_its_wrap(engine, settings, sample):
    """one label, two lines; half an address is a wrong address."""
    result = _process(sample("drivers_license.jpg"), DRIVERS_LICENSE, engine, settings)

    address = result.fields["address"].value
    assert "MABINI" in address
    assert "1109" in address
    # and stops at the next label
    assert "N02-24-123456" not in address


def test_licence_read_as_generic_misses_what_the_type_would_catch(
    engine, settings, sample
):
    """why the type is declared, even on a labelled card: generic can't check formats."""
    result = _process(sample("drivers_license.jpg"), GENERIC, engine, settings)

    assert result.fields["surname"].value is None
    assert result.fields["given_names"].value is None
    assert "dl_codes" not in result.fields
    assert "agency_code" not in result.fields


def test_both_faces_come_back_as_one_record(engine, settings, sample):
    result = _process(
        sample("drivers_license.jpg"),
        DRIVERS_LICENSE,
        engine,
        settings,
        back=sample("drivers_license_back.jpg"),
    )

    assert result.status == "ok"
    assert result.notes == []
    assert result.back_quality is not None and result.back_quality.passed

    fields = result.fields
    # one field map over both captures, in canonical order
    assert list(fields) == [f.name for f in DRIVERS_LICENSE.ordered_fields()]
    assert fields["license_no"].value == "N02-24-123456"
    assert fields["serial_number"].value == "512340987"
    assert fields["organ_donation"].value == "WILL NOT DONATE"
    assert fields["emergency_phone"].value == "09171234567"

    # each field names its capture
    assert fields["license_no"].side == "front"
    assert fields["serial_number"].side == "back"


def test_the_two_captures_blocks_never_collide(engine, settings, sample):
    """one field map indexes both sides, so ids must be distinct."""
    result = _process(
        sample("drivers_license.jpg"),
        DRIVERS_LICENSE,
        engine,
        settings,
        back=sample("drivers_license_back.jpg"),
    )

    assert result.back_blocks
    ids = [b.id for b in result.blocks] + [b.id for b in result.back_blocks]
    assert len(ids) == len(set(ids))

    known = set(ids)
    for field in result.fields.values():
        assert set(field.block_ids) <= known


def test_a_front_only_scan_still_declares_the_back_fields(engine, settings, sample):
    """every declared field is present either way."""
    result = _process(sample("drivers_license.jpg"), DRIVERS_LICENSE, engine, settings)

    assert result.status == "ok"
    assert result.back_quality is None
    assert result.back_blocks == []

    serial = result.fields["serial_number"]
    assert serial.value is None
    assert serial.warning == "the back of the card was not captured"
    assert serial.side == "back"


def test_an_unreadable_back_does_not_cost_the_front(engine, settings, sample):
    """only the back needs retaking."""
    result = _process(
        sample("drivers_license.jpg"),
        DRIVERS_LICENSE,
        engine,
        settings,
        back=sample("blurry.jpg"),
    )

    assert result.status == "ok"
    assert "back_image_rejected" in result.notes
    assert result.back_quality is not None and not result.back_quality.passed
    # the front reads as it would alone...
    assert result.fields["license_no"].value == "N02-24-123456"
    # ...and the back's fields are empty and say why.
    assert result.fields["serial_number"].value is None
    assert result.fields["serial_number"].warning == "the back capture could not be read"


def test_the_same_face_captured_twice_is_flagged(engine, settings, sample):
    """easy to do, and otherwise silent."""
    result = _process(
        sample("drivers_license.jpg"),
        DRIVERS_LICENSE,
        engine,
        settings,
        back=sample("drivers_license.jpg"),
    )

    assert "back_marker_missing" in result.notes
    # advisory: the scan still succeeds
    assert result.status == "ok"
    assert result.fields["license_no"].value == "N02-24-123456"


def test_national_id_front_reads_its_own_fields(engine, settings, sample):
    result = _process(sample("philsys.jpg"), PHILSYS, engine, settings)

    assert result.status == "ok"
    assert result.document_type == "philsys"
    assert result.notes == []

    fields = result.fields
    # the card number is unlabelled
    assert fields["pcn"].value == "3921-4408-7716-2085"
    assert fields["pcn"].source == "ocr"
    # compare characters, not spacing: OCR drops spaces in bold text
    assert fields["last_name"].value.replace(" ", "") == "DELACRUZ"
    assert fields["given_names"].value.replace(" ", "") == "JUANANTONIO"
    assert fields["middle_name"].value == "REYES"
    assert fields["birthdate"].value == "1990-03-14"
    assert "MABINI" in fields["address"].value


def test_the_national_id_s_qr_is_read_and_preferred(engine, settings, sample):
    """fields the payload covers come back as `barcode`; the rest stay with the print."""
    result = _process(
        sample("philsys.jpg"),
        PHILSYS,
        engine,
        settings,
        back=sample("philsys_back.jpg"),
    )

    assert result.status == "ok"
    assert "qr_read" in result.notes
    # print and payload agree, spacing aside
    assert "qr_disagrees_with_print" not in result.notes

    fields = result.fields
    assert fields["last_name"].source == "barcode"
    assert fields["last_name"].value == "DELA CRUZ"
    assert fields["pcn"].source == "barcode"
    assert fields["pcn"].value == "3921-4408-7716-2085"
    assert fields["place_of_birth"].source == "barcode"

    # not in the QR, so read from the print
    assert fields["address"].source == "ocr"
    assert fields["blood_type"].value == "O+"
    assert fields["blood_type"].source == "ocr"
    assert fields["marital_status"].value == "SINGLE"
    assert fields["marital_status"].source == "ocr"


def test_the_qr_repairs_what_the_recogniser_lost(engine, settings, sample):
    """the QR is exact; OCR isn't."""
    printed = _process(sample("philsys.jpg"), PHILSYS, engine, settings)
    with_back = _process(
        sample("philsys.jpg"),
        PHILSYS,
        engine,
        settings,
        back=sample("philsys_back.jpg"),
    )

    # OCR ran the words together; the payload didn't
    assert printed.fields["given_names"].value == "JUANANTONIO"
    assert with_back.fields["given_names"].value == "JUAN ANTONIO"


def test_a_back_with_no_readable_qr_still_reads_its_print(engine, settings, sample):
    """an unreadable QR costs the payload, not the capture."""
    result = _process(
        sample("philsys.jpg"),
        PHILSYS,
        engine,
        settings,
        back=sample("drivers_license_back.jpg"),
    )

    assert result.status == "ok"
    assert "qr_not_found" in result.notes
    assert "qr_read" not in result.notes
    # the front is untouched
    assert result.fields["pcn"].value == "3921-4408-7716-2085"
    assert result.fields["pcn"].source == "ocr"


def test_a_front_only_national_id_scan_declares_the_back_s_fields(
    engine, settings, sample
):
    result = _process(sample("philsys.jpg"), PHILSYS, engine, settings)

    assert result.fields["blood_type"].value is None
    assert result.fields["blood_type"].warning == "the back of the card was not captured"
    # and nothing is claimed about a QR never in frame
    assert not [note for note in result.notes if note.startswith("qr")]
    # the exception to "every field comes back": suffix has no anchor, so it's
    # absent without a QR
    assert "suffix" not in result.fields


def test_the_qr_is_not_hunted_for_on_a_type_that_has_none(engine, settings, sample):
    """on the licence back it could only find a false positive."""
    result = _process(
        sample("drivers_license.jpg"),
        DRIVERS_LICENSE,
        engine,
        settings,
        back=sample("drivers_license_back.jpg"),
    )

    assert not [note for note in result.notes if note.startswith("qr")]
    assert "qr" not in result.timing_ms
