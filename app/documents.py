"""the ID types: their fields, label anchors and marker text.

the type is chosen before capture, so fields, labels and formats are scoped to
one card. to add a type, add a DocumentSpec below; the catalog endpoint and
the review form follow from it. see docs/HOW-IT-WORKS.md.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LinePlacement:
    """position in a label-free stack of values.

    `line` counts down from the anchor (0). `pattern` pulls one field out of a
    shared line: first group, or the whole match.
    """

    line: int
    pattern: str | None = None
    # this line and every line after it (wrapped addresses)
    to_end: bool = False


@dataclass(frozen=True)
class FieldSpec:
    """one field on one document type."""

    name: str
    label: str
    validator: str
    # labels to fuzzy-match. the first is named in warnings, so use the card's wording.
    anchors: tuple[str, ...] = ()
    direction: str = "right_or_below"
    placement: LinePlacement | None = None
    # extracts the value from a block OCR merged with a neighbour. tried before
    # the whole text, so it can only help. first group, or the whole match.
    pattern: str | None = None
    # find by the value's own format, not a label. strict validators only:
    # `name` would match half the card.
    self_anchored: bool = False
    required: bool = True
    # follow wrapped lines down to the next label. known layouts only.
    multiline: bool = False
    hint: str | None = None
    # slot in CANONICAL_ORDER. None sorts after the canonical block.
    canonical: str | None = None
    # read only to split into last/first/middle_name; never answered itself
    split_name: bool = False
    # filled from another field (e.g. a split), never read directly
    derived: bool = False


@dataclass(frozen=True)
class DocumentSpec:
    id: str
    label: str
    description: str
    fields: tuple[FieldSpec, ...]
    # text the card should carry. a miss only warns, never rejects.
    markers: tuple[str, ...] = ()
    # look for an ICAO 9303 MRZ
    has_mrz: bool = False
    # decode a QR on the back (philid only)
    has_qr: bool = False
    # field whose format marks the top of the label-free stack. front only.
    anchor_field: str | None = None
    guidance: str | None = None

    # --- the back: a second capture of the same record ----------------------
    back_fields: tuple[FieldSpec, ...] = ()
    # wording only the back carries, to catch the same face sent twice
    back_markers: tuple[str, ...] = ()
    back_guidance: str | None = None
    # shown under the back capture: how much of that face is read
    back_caption: str | None = None

    @property
    def has_back(self) -> bool:
        return bool(self.back_fields)

    def fields_for(self, side: str = "front") -> tuple[FieldSpec, ...]:
        return self.back_fields if side == "back" else self.fields

    def markers_for(self, side: str = "front") -> tuple[str, ...]:
        return self.back_markers if side == "back" else self.markers

    def all_fields(self) -> tuple[FieldSpec, ...]:
        """both faces, front first, in card order."""
        return self.fields + self.back_fields

    def ordered_fields(self) -> tuple[FieldSpec, ...]:
        """both faces in canonical output order. stable, so extras keep card order."""
        answered = (f for f in self.all_fields() if not f.split_name)
        return tuple(sorted(answered, key=_canonical_rank))

    def side_of(self, field_name: str) -> str:
        return "back" if any(f.name == field_name for f in self.back_fields) else "front"

    def field_map(self, side: str = "front") -> dict[str, FieldSpec]:
        return {spec.name: spec for spec in self.fields_for(side)}

    def anchor_vocabulary(self, side: str = "front") -> set[str]:
        """every label on this face, i.e. what a value must not be.

        per face, not per card: the back's "name" would otherwise filter out the
        front's "NONE" (scores 75, over the 74 threshold).
        """
        return {anchor for spec in self.fields_for(side) for anchor in spec.anchors}


# --- the canonical output order ----------------------------------------------
# every type answers in this order, limited to its own fields. fields with no
# slot (PIN, licence number, expiry) follow in printed order.
CANONICAL_ORDER: tuple[str, ...] = (
    "first_name",
    "middle_name",
    "last_name",
    "suffix",
    "address",
    "place_of_birth",
    "date_of_birth",
    "gender",
    "nationality",
    "height_cm",
    "weight",
    "blood_type",
    "contact_person_name",
    "contact_person_address",
    "contact_person_phone_no",
)

# philhealth answers its one name line unsplit, sorted at the start of the names
_CANONICAL_ALIASES: dict[str, str] = {"full_name": "first_name"}

_CANONICAL_INDEX: dict[str, int] = {
    name: position for position, name in enumerate(CANONICAL_ORDER)
}


def _canonical_rank(spec: FieldSpec) -> int:
    """canonical fields in order, the rest after."""
    if spec.canonical is None:
        return len(CANONICAL_ORDER)
    return _CANONICAL_INDEX[_CANONICAL_ALIASES.get(spec.canonical, spec.canonical)]


# --- the types ---------------------------------------------------------------

PHILHEALTH = DocumentSpec(
    id="philhealth",
    label="PhilHealth ID",
    description="Philippine Health Insurance Corporation member card",
    markers=("philhealth", "philippine health insurance"),
    anchor_field="philhealth_pin",
    guidance=(
        "Lay the card flat with the PhilHealth logo visible. The member number "
        "and every line under it must be in frame."
    ),
    # no labels, just a stack under the PIN:
    #
    #     12-345678901-2                              <- anchor, line 0
    #     DELA CRUZ, JUAN SANTOS                      <- line 1
    #     JAN 15, 1990 - MALE                         <- line 2, two fields
    #     PUROK 1, POBLACION, SAN ISIDRO, SURIGAO     <- line 3
    #     DEL NORTE - 8403                            <- wraps
    #
    # anchors stay for the older labelled design, as a fallback.
    fields=(
        FieldSpec(
            name="philhealth_pin",
            label="PhilHealth number (PIN)",
            validator="philhealth_pin",
            placement=LinePlacement(line=0),
            # longest first: "pin" matches loosely. no "philhealth no": it
            # scores 91 against the logo.
            anchors=(
                "philhealth identification number",
                "identification number",
                "pin",
            ),
            hint="12 digits, e.g. 18-201579227-3",
        ),
        FieldSpec(
            name="full_name",
            label="Name",
            canonical="full_name",
            validator="name",
            placement=LinePlacement(line=1),
            # one line, surname first; kept whole
            anchors=("name", "member name", "pangalan"),
            hint="As printed: SURNAME, GIVEN NAMES",
        ),
        FieldSpec(
            name="birthdate",
            label="Date of birth",
            canonical="date_of_birth",
            validator="birthdate",
            # everything before "- MALE" / "- FEMALE"
            placement=LinePlacement(
                line=2, pattern=r"^(.+?)\s*[-\u2013\u2014]\s*(?:MALE|FEMALE|M|F)\s*$"
            ),
            anchors=("date of birth", "birthdate", "petsa ng kapanganakan"),
        ),
        FieldSpec(
            name="sex",
            label="Sex",
            canonical="gender",
            validator="sex",
            placement=LinePlacement(
                line=2, pattern=r"[-\u2013\u2014]\s*(MALE|FEMALE|M|F)\s*$"
            ),
            anchors=("sex", "gender", "kasarian"),
        ),
        FieldSpec(
            name="address",
            label="Address",
            canonical="address",
            validator="text",
            placement=LinePlacement(line=3, to_end=True),
            anchors=("address", "tirahan"),
            required=False,
        ),
    ),
)


DRIVERS_LICENSE = DocumentSpec(
    id="drivers_license",
    label="Driver's License",
    description="LTO driver's licence (Land Transportation Office)",
    markers=("land transportation office", "driver's license"),
    guidance=(
        "Photograph the front of the licence, flat and filling the frame. The "
        "back carries the serial number and emergency contact; neither is read "
        "here, so only the front needs capturing."
    ),
    # labels sit in rows above their values, so everything anchors "below":
    #
    #     Nationality  Sex  Date of Birth  Weight (kg)  Height(m)
    #     PHL          M    1990/01/15     68           1.72
    fields=(
        FieldSpec(
            name="full_name",
            label="Name",
            canonical="full_name",
            validator="name",
            direction="below",
            # the whole phrase only: "last name" would match as a prefix and
            # leave "First Name, Middle Name" as the value
            anchors=("last name, first name, middle name",),
            # first/middle boundary is a flagged guess; see _split_surname_first
            split_name=True,
        ),
        FieldSpec(
            name="first_name",
            label="First name",
            canonical="first_name",
            validator="name",
            derived=True,
            hint="Split from the name line — check against the card",
        ),
        FieldSpec(
            name="middle_name",
            label="Middle name",
            canonical="middle_name",
            validator="name",
            derived=True,
            required=False,
            hint="Split from the name line — check against the card",
        ),
        FieldSpec(
            name="last_name",
            label="Last name",
            canonical="last_name",
            validator="name",
            derived=True,
            hint="Everything before the comma",
        ),
        FieldSpec(
            name="nationality",
            label="Nationality",
            canonical="nationality",
            validator="name",
            direction="below",
            anchors=("nationality",),
            hint="Three letters, e.g. PHL",
        ),
        FieldSpec(
            name="sex",
            label="Sex",
            canonical="gender",
            validator="sex",
            direction="below",
            anchors=("sex",),
        ),
        FieldSpec(
            name="birthdate",
            label="Date of birth",
            canonical="date_of_birth",
            validator="birthdate",
            direction="below",
            anchors=("date of birth",),
            # this row often reaches OCR as one block
            pattern=r"\d{4}[/\-.]\d{1,2}[/\-.]\d{1,2}",
            hint="The card prints YYYY/MM/DD",
        ),
        FieldSpec(
            name="weight_kg",
            label="Weight (kg)",
            canonical="weight",
            validator="weight_kg",
            direction="below",
            anchors=("weight (kg)", "weight"),
            required=False,
        ),
        FieldSpec(
            name="height_cm",
            label="Height (cm)",
            canonical="height_cm",
            validator="height_cm",
            direction="below",
            # card prints metres; see validate_height_cm
            anchors=("height (m)", "height"),
            required=False,
            hint="The card prints metres; this is the same height in cm",
        ),
        FieldSpec(
            name="address",
            label="Address",
            canonical="address",
            validator="text",
            direction="below",
            multiline=True,
            anchors=("address",),
            required=False,
        ),
        FieldSpec(
            name="license_no",
            label="License number",
            validator="lto_license_no",
            direction="below",
            anchors=("license no", "licence no", "license number"),
            # shares a line (and often a block) with the expiry date
            pattern=r"[A-Za-z0-9]{3}-\d{2}-\d{6}",
            hint="Agency code, year, sequence — e.g. K07-24-001409",
        ),
        FieldSpec(
            name="expiry",
            label="Expiration date",
            validator="expiry",
            direction="below",
            anchors=("expiration date", "expiry date"),
            # the other half of that block
            pattern=r"\d{4}[/\-.]\d{1,2}[/\-.]\d{1,2}",
        ),
        FieldSpec(
            name="agency_code",
            label="Agency code",
            validator="lto_agency_code",
            direction="below",
            anchors=("agency code",),
            # repeats the licence number's prefix
            hint="Issuing office, e.g. K07",
        ),
        FieldSpec(
            name="blood_type",
            label="Blood type",
            canonical="blood_type",
            validator="blood_type",
            direction="below",
            anchors=("blood type",),
            required=False,
        ),
        FieldSpec(
            name="eyes_color",
            label="Eyes color",
            validator="text",
            direction="below",
            anchors=("eyes color", "eye color"),
            required=False,
        ),
        FieldSpec(
            name="dl_codes",
            label="DL codes",
            validator="dl_codes",
            direction="below",
            # current card only; "restrictions" is the old numeric design
            anchors=("dl codes",),
            hint="Vehicle categories, e.g. A,A1,B,B1,B2",
        ),
        FieldSpec(
            name="conditions",
            label="Conditions",
            validator="conditions",
            direction="below",
            anchors=("conditions",),
            hint="NONE, or the numbers printed on the card",
        ),
    ),
    # the back is mostly fixed legends. the PDF417 is encrypted (no LTO key),
    # so only these printed fields are read.
    back_markers=("in case of emergency", "organ donation"),
    back_guidance=(
        "Now the back, same lighting. The serial number and the emergency "
        "contact are what is read from it — the code tables are the same on "
        "every card and the barcode is encrypted, so neither is used."
    ),
    back_caption=(
        "Most of this face is the code tables, which are the same on every "
        "card. The barcode is encrypted and is not read."
    ),
    back_fields=(
        FieldSpec(
            name="serial_number",
            label="Serial number",
            validator="lto_serial_no",
            direction="below",
            anchors=("serial number", "serial no"),
        ),
        FieldSpec(
            name="organ_donation",
            label="Organ donation",
            validator="organ_donation",
            # printed sideways; found by its wording
            self_anchored=True,
            required=False,
        ),
        # sideways too, but each line arrives as one "LABEL: VALUE" block
        FieldSpec(
            name="emergency_name",
            label="Emergency contact",
            canonical="contact_person_name",
            validator="name",
            anchors=("name",),
            required=False,
        ),
        FieldSpec(
            name="emergency_address",
            label="Emergency contact address",
            canonical="contact_person_address",
            validator="text",
            anchors=("address",),
            required=False,
        ),
        FieldSpec(
            name="emergency_phone",
            label="Emergency contact number",
            canonical="contact_person_phone_no",
            validator="phone_ph",
            anchors=("tel no", "telephone no", "contact no"),
            required=False,
            hint="e.g. 09171234567",
        ),
    ),
)


PHILSYS = DocumentSpec(
    id="philsys",
    label="Philippine National ID",
    description="PhilID / PhilSys card (Philippine Statistics Authority)",
    markers=("pambansang pagkakakilanlan", "philippine identification card"),
    guidance=(
        "Photograph the front flat and filling the frame. The back carries the "
        "sex, blood type, place of birth and the QR code, and the QR is worth "
        "capturing: it repeats most of the front in machine-readable form."
    ),
    # bilingual labels above values. anchors are the whole pair, with the
    # english half as a fallback for when OCR splits it.
    fields=(
        FieldSpec(
            name="pcn",
            label="PhilSys card number",
            validator="philsys_pcn",
            # unlabelled, but nothing else on the card is 16 digits
            self_anchored=True,
            hint="Sixteen digits, e.g. 1234-5678-9012-3456",
        ),
        FieldSpec(
            name="last_name",
            label="Last name",
            canonical="last_name",
            validator="name",
            direction="below",
            anchors=("apelyido/last name", "last name"),
        ),
        FieldSpec(
            name="given_names",
            label="Given names",
            canonical="first_name",
            validator="name",
            direction="below",
            anchors=("mga pangalan/given names", "given names"),
        ),
        FieldSpec(
            name="middle_name",
            label="Middle name",
            canonical="middle_name",
            validator="name",
            direction="below",
            anchors=("gitnang apelyido/middle name", "middle name"),
            required=False,
        ),
        FieldSpec(
            name="suffix",
            label="Suffix",
            canonical="suffix",
            validator="name",
            # not printed; only the QR fills it. having no anchors, it's absent
            # from the response (not empty) when there's no QR.
            required=False,
            hint="JR, III — read from the QR code, not the print",
        ),
        FieldSpec(
            name="birthdate",
            label="Date of birth",
            canonical="date_of_birth",
            validator="birthdate",
            direction="below",
            anchors=("petsa ng kapanganakan/date of birth", "date of birth"),
            hint="The card spells the month: OCTOBER 23, 1996",
        ),
        FieldSpec(
            name="address",
            label="Address",
            canonical="address",
            validator="text",
            direction="below",
            multiline=True,
            anchors=("tirahan/address", "address"),
            required=False,
        ),
    ),
    back_markers=("if found please return to the nearest psa office", "psa gov ph"),
    back_guidance=(
        "Now the back, same lighting, with the QR code fully inside the frame "
        "and unglared. Four more fields are printed there, and the QR repeats "
        "the name, birth date and card number the front carries."
    ),
    back_caption=(
        "The QR code is read as well as the print. Where it covers a field it "
        "is used in preference — it cannot be misread the way text can."
    ),
    back_fields=(
        FieldSpec(
            name="date_issued",
            label="Date of issue",
            validator="issue_date",
            direction="below",
            anchors=("araw ng pagkakaloob/date of issue", "date of issue"),
        ),
        FieldSpec(
            name="sex",
            label="Sex",
            canonical="gender",
            validator="sex",
            direction="below",
            anchors=("kasarian/sex", "sex"),
        ),
        FieldSpec(
            name="blood_type",
            label="Blood type",
            canonical="blood_type",
            validator="blood_type",
            direction="below",
            anchors=("uri ng dugo/blood type", "blood type"),
            required=False,
        ),
        FieldSpec(
            name="marital_status",
            label="Marital status",
            validator="marital_status",
            direction="below",
            anchors=("kalagayang sibil/marital status", "marital status"),
            required=False,
        ),
        FieldSpec(
            name="place_of_birth",
            label="Place of birth",
            canonical="place_of_birth",
            validator="text",
            direction="below",
            multiline=True,
            anchors=("lugar ng kapanganakan/place of birth", "place of birth"),
        ),
    ),
    # see qr.py
    has_qr=True,
)


GENERIC = DocumentSpec(
    id="generic",
    label="Other / unknown ID",
    description="Best-effort read of any labelled card, plus passport MRZ",
    has_mrz=True,
    guidance=(
        "No layout is assumed. Expect more fields to need correcting than on a "
        "recognised type."
    ),
    fields=(
        FieldSpec(
            name="surname",
            label="Surname",
            canonical="last_name",
            validator="name",
            anchors=("surname", "last name", "apelyido", "family name"),
        ),
        FieldSpec(
            name="given_names",
            label="Given names",
            canonical="first_name",
            validator="name",
            anchors=("given names", "given name", "first name", "pangalan", "forenames"),
        ),
        FieldSpec(
            name="middle_name",
            label="Middle name",
            canonical="middle_name",
            validator="name",
            anchors=("middle name", "gitnang apelyido", "middle initial"),
            required=False,
        ),
        FieldSpec(
            name="birthdate",
            label="Date of birth",
            canonical="date_of_birth",
            validator="birthdate",
            anchors=("date of birth", "birthdate", "dob", "kapanganakan", "birth date"),
        ),
        FieldSpec(
            name="sex",
            label="Sex",
            canonical="gender",
            validator="sex",
            anchors=("sex", "gender", "kasarian"),
        ),
        FieldSpec(
            name="nationality",
            label="Nationality",
            canonical="nationality",
            validator="name",
            anchors=("nationality", "citizenship"),
            required=False,
        ),
        FieldSpec(
            name="id_number",
            label="ID number",
            validator="id_number",
            anchors=(
                "id no",
                "id number",
                "document no",
                "licence no",
                "license no",
                "card no",
                "crn",
            ),
        ),
        FieldSpec(
            name="expiry",
            label="Date of expiry",
            validator="expiry",
            anchors=("date of expiry", "expiry date", "expires", "valid until"),
            required=False,
        ),
        FieldSpec(
            name="address",
            label="Address",
            canonical="address",
            validator="text",
            anchors=("address", "tirahan", "residence"),
            required=False,
        ),
    ),
)


# picker order: known types first, fallback last
DOCUMENTS: tuple[DocumentSpec, ...] = (PHILHEALTH, DRIVERS_LICENSE, PHILSYS, GENERIC)

DEFAULT_DOCUMENT_ID = GENERIC.id

_BY_ID: dict[str, DocumentSpec] = {doc.id: doc for doc in DOCUMENTS}


def get_document(document_id: str | None) -> DocumentSpec | None:
    """spec for an id, or None if unknown. no id means generic."""
    if document_id is None:
        return _BY_ID[DEFAULT_DOCUMENT_ID]
    return _BY_ID.get(document_id)


def document_ids() -> list[str]:
    return [doc.id for doc in DOCUMENTS]
