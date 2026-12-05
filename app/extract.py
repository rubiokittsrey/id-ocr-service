"""OCR blocks -> the fields a document type declares.

strategies, each filling only what the last left empty:
  1. MRZ: check-digit verified, so it wins outright
  2. stacked: label-free cards, anchored on one field's format
  3. labels: fuzzy-match a label, take the nearest valid block right or below

no fixed coordinate ROIs. merge_qr_fields runs later, once both faces are
merged. see docs/HOW-IT-WORKS.md.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field as dataclass_field

from rapidfuzz import fuzz

from .documents import GENERIC, DocumentSpec, FieldSpec, LinePlacement
from .qr import QrRead
from .schemas import Box, ExtractedField, TextBlock
from .validate import (
    VALIDATORS,
    ValidationResult,
    mrz_check_ok,
    mrz_date_to_iso,
    validate_name,
)

# real misreads score 75+ ("Bmhdate"/"birthdate" 75.0); the nearest false match
# is 69.6. re-measure if similar labels are added.
LABEL_MATCH_THRESHOLD = 74.0

# loose on purpose: a marker miss only warns
MARKER_MATCH_THRESHOLD = 80.0

# geometry tolerances, in normalised units
_MIN_VERTICAL_OVERLAP = 0.35
_MIN_HORIZONTAL_OVERLAP = 0.25
_MAX_RIGHT_GAP = 0.45
_MAX_BELOW_GAP = 0.06
# fractions of the label's height: allowed overlap below, and minimum start offset
_BELOW_OVERLAP_ALLOWANCE = 0.45
_MIN_LINE_OFFSET = 0.35
_MAX_CANDIDATES = 3

# same line if vertical spans overlap this much; works across font sizes
_SAME_LINE_OVERLAP = 0.5
# left-edge drift still counted as the anchor's column (allows slight angles)
_STACK_LEFT_TOLERANCE = 0.10
# max gap to a block that continues a line rightward
_STACK_CONTINUATION_GAP = 0.15


@dataclass
class ExtractResult:
    fields: dict[str, ExtractedField]
    # how values were read: mrz_td3 / mrz_td1 / stacked / labels
    layout: str = "labels"
    # document-level note codes
    notes: list[str] = dataclass_field(default_factory=list)


def extract_fields(
    blocks: list[TextBlock],
    document: DocumentSpec | None = None,
    side: str = "front",
) -> ExtractResult:
    """the fields `document` declares for `side`, and only those.

    each face is extracted on its own; the caller merges them.
    """
    spec = document or GENERIC
    field_specs = spec.fields_for(side)
    notes = _document_notes(blocks, spec, side)

    fields: dict[str, ExtractedField] = {}
    layout = "labels"

    # MRZ only where the type has one, front only; elsewhere it's a false positive
    mrz_lines = _find_mrz_lines(blocks) if spec.has_mrz and side == "front" else []
    if mrz_lines:
        mrz_fields, layout = _parse_mrz(mrz_lines)
        # keep only the MRZ fields this type declares
        declared = {f.name for f in field_specs}
        fields.update({k: v for k, v in mrz_fields.items() if k in declared})

    mrz_block_ids = {block.id for block, _ in mrz_lines}
    ocr_pool = [b for b in blocks if b.id not in mrz_block_ids]
    vocabulary = spec.anchor_vocabulary(side)

    # label-free stack first; label anchoring below fills the gaps (older designs)
    stacked = _stacked_fields(ocr_pool, spec) if side == "front" else {}
    for name, resolved in stacked.items():
        fields.setdefault(name, resolved)
        if fields[name].value is None and resolved.value is not None:
            fields[name] = resolved
        if fields[name] is resolved and resolved.value is not None:
            layout = "stacked"

    for field_spec in field_specs:
        if field_spec.derived:
            continue
        existing = fields.get(field_spec.name)
        if existing is not None and existing.value is not None:
            continue
        if field_spec.self_anchored:
            resolved, judged = _self_anchored(field_spec, ocr_pool)
        elif not field_spec.anchors:
            # no anchors: keep the stack's result and its warning
            if existing is not None:
                fields[field_spec.name] = existing
            continue
        else:
            resolved, judged = _extract_one(field_spec, ocr_pool, vocabulary)
        if resolved.value is None and existing is not None:
            # both failed: a validator's complaint beats "no label found"
            fields[field_spec.name] = resolved if judged else existing
        else:
            fields[field_spec.name] = resolved

    for field_spec in field_specs:
        if field_spec.split_name and field_spec.name in fields:
            fields.update(_split_surname_first(fields.pop(field_spec.name)))

    return ExtractResult(
        fields={f.name: fields[f.name] for f in field_specs if f.name in fields},
        layout=layout,
        notes=notes,
    )


# an unmarked split is a guess, so cap it under the review threshold
NAME_SPLIT_GUESS_CONFIDENCE = 0.5


def _split_surname_first(line: ExtractedField) -> dict[str, ExtractedField]:
    """split "SURNAME, FIRST MIDDLE" into last/first/middle_name.

    the comma marks the surname. the first/middle boundary isn't printed, so the
    last word is taken as the middle name and both are flagged as a guess.
    """

    def part(value: str | None, confidence: float, warning: str | None) -> ExtractedField:
        return ExtractedField(
            value=value,
            confidence=confidence if value is not None else 0.0,
            source=line.source,
            warning=warning,
            block_ids=list(line.block_ids),
            label_block_id=line.label_block_id,
        )

    if line.value is None:
        missing = part(None, 0.0, line.warning)
        return {
            "last_name": missing,
            "first_name": missing.model_copy(),
            "middle_name": missing.model_copy(),
        }

    surname, comma, given = line.value.partition(",")
    if not comma:
        # keep the read in the warning
        warning = (
            f'read "{line.value}" but found no comma marking where the surname '
            "ends, so the name was not split"
        )
        return {
            "last_name": part(None, 0.0, warning),
            "first_name": part(None, 0.0, warning),
            "middle_name": part(None, 0.0, warning),
        }

    last = validate_name(surname)
    last_name = part(
        last.value,
        round(line.confidence * last.confidence_factor, 4),
        last.warning,
    )

    words = given.replace(",", " ").split()
    guess = min(line.confidence, NAME_SPLIT_GUESS_CONFIDENCE)
    if not words:
        warning = "nothing was read after the surname"
        first_name = part(None, 0.0, warning)
        middle_name = part(None, 0.0, warning)
    elif len(words) == 1:
        # no middle name, or OCR ran the names together
        first_name = part(
            words[0],
            guess,
            "only one given name was read; if the card prints a middle name, "
            "OCR may have run it into this one",
        )
        middle_name = part(None, 0.0, "no middle name was read after the first name")
    else:
        warning = (
            "guessed: the card does not mark where the middle name begins, so "
            "the last word was taken as the middle name"
        )
        first_name = part(" ".join(words[:-1]), guess, warning)
        middle_name = part(words[-1], guess, warning)

    return {"last_name": last_name, "first_name": first_name, "middle_name": middle_name}


# QR reads are exact or nothing, so they get the pipeline's confidence cap
QR_CONFIDENCE = 0.99


def merge_qr_fields(
    fields: dict[str, ExtractedField],
    read: QrRead,
    spec: DocumentSpec,
) -> list[str]:
    """fold a QR payload into the merged fields. mutates `fields`, returns notes.

    the QR wins where it has a value. a disagreement with the print is flagged,
    with the printed value in the warning, never tidied away.
    """
    notes: list[str] = []
    if read.note:
        notes.append(read.note)
    if not read.ok:
        return notes

    declared = {field.name: field for field in spec.all_fields()}
    disagreed = False
    rejected = False

    for name, raw in read.values.items():
        field_spec = declared.get(name)
        if field_spec is None:
            continue

        result = VALIDATORS[field_spec.validator](raw)
        existing = fields.get(name)

        if not result.ok:
            # flag it, but never overwrite a printed value that validated
            rejected = True
            if existing is None or existing.value is None:
                fields[name] = ExtractedField(
                    value=None,
                    confidence=0.0,
                    source="barcode",
                    warning=f"the QR code's value failed validation: {result.warning}",
                )
            continue

        warning = None
        if existing is not None and _disagrees(existing.value, result.value):
            disagreed = True
            warning = f'the printed value reads "{existing.value}"'

        fields[name] = ExtractedField(
            value=result.value,
            confidence=round(QR_CONFIDENCE * result.confidence_factor, 4),
            source="barcode",
            warning=warning,
        )

    notes.append("qr_read")
    if disagreed:
        notes.append("qr_disagrees_with_print")
    if rejected:
        notes.append("qr_value_rejected")
    return notes


def _disagrees(printed: str | None, from_qr: str) -> bool:
    """differ beyond spacing: OCR drops spaces in bold names ("DELACRUZ")."""
    if printed is None:
        return False
    return _normalise(printed) != _normalise(from_qr)


def _document_notes(
    blocks: list[TextBlock], spec: DocumentSpec, side: str = "front"
) -> list[str]:
    """warn, never reject, when a face lacks its marker text.

    catches the wrong type picked, or the same face sent twice. advisory, since
    OCR missing a stylised header is more common.
    """
    markers = spec.markers_for(side)
    code = "back_marker_missing" if side == "back" else "document_marker_missing"
    if not markers:
        return []

    haystack = "".join(_normalise(block.text) for block in blocks)
    if not haystack:
        return []

    found = any(
        float(fuzz.partial_ratio(_normalise(marker), haystack))
        >= MARKER_MATCH_THRESHOLD
        for marker in markers
    )
    return [] if found else [code]


# --- stacked layout (label-free cards) --------------------------------------


@dataclass
class _Line:
    """one printed line: same-height blocks, left to right."""

    text: str
    block_ids: list[str]
    x: float
    y: float
    score: float


def _stacked_fields(
    blocks: list[TextBlock], spec: DocumentSpec
) -> dict[str, ExtractedField]:
    """read a label-free column, anchored by one field's format. placed fields only."""
    if spec.anchor_field is None:
        return {}

    placed = [f for f in spec.fields if f.placement is not None]
    if not placed:
        return {}

    anchor = _find_anchor(blocks, spec)
    if anchor is None:
        anchor_label = spec.field_map()[spec.anchor_field].label.lower()
        return {
            field.name: ExtractedField(
                value=None,
                confidence=0.0,
                source="ocr",
                warning=(
                    f"no {anchor_label} was found on the card"
                    if field.name == spec.anchor_field
                    else f"the {anchor_label} anchors every other value, and it "
                    "could not be found"
                ),
            )
            for field in placed
        }

    stack = _column_below(blocks, anchor)
    resolved: dict[str, ExtractedField] = {}

    for field in placed:
        assert field.placement is not None  # filtered above
        resolved[field.name] = _read_placed_field(field, field.placement, stack)

    return resolved


def _read_placed_field(
    field: FieldSpec, placement: LinePlacement, stack: list[_Line]
) -> ExtractedField:
    line_index = placement.line

    if line_index >= len(stack):
        return ExtractedField(
            value=None,
            confidence=0.0,
            source="ocr",
            warning=f"the card has no line {line_index} under the member number",
        )

    chosen = stack[line_index:] if placement.to_end else [stack[line_index]]
    text = " ".join(line.text for line in chosen)
    block_ids = [bid for line in chosen for bid in line.block_ids]
    score = min(line.score for line in chosen)

    if placement.pattern is not None:
        match = re.search(placement.pattern, text, re.IGNORECASE)
        if match is None:
            return ExtractedField(
                value=None,
                confidence=0.0,
                source="ocr",
                warning=f"{text!r} is not shaped like a {field.label.lower()}",
                block_ids=block_ids,
            )
        text = match.group(1) if match.groups() else match.group(0)

    result = VALIDATORS[field.validator](text)
    if not result.ok:
        return ExtractedField(
            value=None,
            confidence=0.0,
            source="ocr",
            warning=result.warning,
            block_ids=block_ids,
        )

    return ExtractedField(
        value=result.value,
        # no label, so no label confidence to fold in
        confidence=round(min(score * result.confidence_factor, 0.99), 4),
        source="ocr",
        block_ids=block_ids,
    )


def _group_lines(blocks: list[TextBlock]) -> list[_Line]:
    """rejoin same-height blocks: OCR splits a printed line at wide gaps."""
    ordered = sorted(blocks, key=lambda b: (b.box.y, b.box.x))
    groups: list[list[TextBlock]] = []

    for block in ordered:
        for group in groups:
            if any(_vertical_overlap(other.box, block.box) >= _SAME_LINE_OVERLAP
                   for other in group):
                group.append(block)
                break
        else:
            groups.append([block])

    lines: list[_Line] = []
    for group in groups:
        group.sort(key=lambda b: b.box.x)
        lines.append(
            _Line(
                text=" ".join(b.text for b in group),
                block_ids=[b.id for b in group],
                x=min(b.box.x for b in group),
                y=min(b.box.y for b in group),
                score=min(b.score for b in group),
            )
        )

    lines.sort(key=lambda line: line.y)
    return lines


def _find_anchor(blocks: list[TextBlock], spec: DocumentSpec) -> TextBlock | None:
    """topmost block that passes the anchor field's validator."""
    anchor_spec = spec.field_map().get(spec.anchor_field or "")
    if anchor_spec is None:
        return None

    validator = VALIDATORS[anchor_spec.validator]
    matches = [b for b in blocks if validator(b.text).ok]
    if not matches:
        return None
    return min(matches, key=lambda b: b.box.y)


def _column_below(blocks: list[TextBlock], anchor: TextBlock) -> list[_Line]:
    """the anchor line and the lines below it that share its left edge.

    filter to the column before grouping lines, so a same-height photo or logo
    isn't merged in. nothing above the anchor counts (skips the header).
    """
    top = anchor.box.y - anchor.box.h * 0.5
    below = [block for block in blocks if block.box.y >= top]

    # seeds: blocks on the column's left edge
    seeds = [
        block
        for block in below
        if abs(block.box.x - anchor.box.x) <= _STACK_LEFT_TOLERANCE
    ]
    chosen: dict[str, TextBlock] = {block.id: block for block in seeds}

    # a same-line block to a seed's right continues it; to its left is something else
    for block in below:
        if block.id in chosen:
            continue
        for seed in seeds:
            if (
                _vertical_overlap(seed.box, block.box) >= _SAME_LINE_OVERLAP
                and block.box.x >= seed.box.x
                and block.box.x - (seed.box.x + seed.box.w)
                <= _STACK_CONTINUATION_GAP
            ):
                chosen[block.id] = block
                break

    return _group_lines(list(chosen.values()))


# --- fields that are their own anchor ---------------------------------------


def _self_anchored(
    spec: FieldSpec, blocks: list[TextBlock]
) -> tuple[ExtractedField, bool]:
    """first block, in reading order, that passes the field's validator."""
    validator = VALIDATORS[spec.validator]

    for block in sorted(blocks, key=lambda b: (b.box.y, b.box.x)):
        result = validator(block.text)
        if not result.ok:
            continue
        return (
            ExtractedField(
                value=result.value,
                # no label confidence, as in the stacked layout
                confidence=round(
                    min(block.score * result.confidence_factor, 0.99), 4
                ),
                source="ocr",
                block_ids=[block.id],
            ),
            True,
        )

    return (
        ExtractedField(
            value=None,
            confidence=0.0,
            source="ocr",
            warning=f"nothing on this side reads as {spec.label.lower()}",
        ),
        False,
    )


# --- label-anchored extraction ---------------------------------------------


def _extract_one(
    spec: FieldSpec, blocks: list[TextBlock], vocabulary: set[str]
) -> tuple[ExtractedField, bool]:
    """resolve one field by label. also returns whether a candidate was validated."""
    validator = VALIDATORS[spec.validator]
    labels = list(spec.anchors)
    direction = spec.direction

    label_block, ratio, inline_text = _find_label_block(blocks, labels, vocabulary)
    if label_block is None:
        return (
            ExtractedField(
                value=None,
                confidence=0.0,
                source="ocr",
                warning=f"no label matching {labels[0]!r} found on the card",
            ),
            False,
        )

    label_confidence = ratio / 100.0
    attempts: list[ValidationResult] = []

    def accept(
        result: ValidationResult, seed: TextBlock, seed_text: str
    ) -> ExtractedField:
        """build the field, plus any wrapped lines."""
        used = [seed]
        if spec.multiline:
            continuation = _wrapped_continuation(seed, blocks, vocabulary)
            if continuation:
                joined = " ".join([seed_text, *(b.text for b in continuation)])
                extended = validator(joined)
                # only if the longer read still validates
                if extended.ok:
                    result = extended
                    used = [seed, *continuation]

        return ExtractedField(
            value=result.value,
            confidence=_confidence(
                label_confidence, min(b.score for b in used), result
            ),
            source="ocr",
            block_ids=[b.id for b in used],
            label_block_id=label_block.id,
        )

    # label and value in one block: "SURNAME: DELA CRUZ"
    if inline_text:
        for text in _readings(inline_text, spec.pattern):
            result = validator(text)
            attempts.append(result)
            if result.ok:
                return accept(result, label_block, text), True

    for candidate in _candidates(label_block, blocks, direction, vocabulary):
        for text in _readings(candidate.text, spec.pattern):
            result = validator(text)
            attempts.append(result)
            if result.ok:
                return accept(result, candidate, text), True

    warning = next(
        (a.warning for a in attempts if a.warning),
        "no text found next to label",
    )
    return (
        ExtractedField(
            value=None,
            confidence=0.0,
            source="ocr",
            warning=warning,
            label_block_id=label_block.id,
        ),
        bool(attempts),
    )


def _readings(text: str, pattern: str | None) -> list[str]:
    """pattern match first, then the whole text: a pattern never costs a field."""
    if pattern is None:
        return [text]

    match = re.search(pattern, text)
    if match is None:
        return [text]

    caught = match.group(1) if match.groups() else match.group(0)
    return [caught, text] if caught != text else [text]


def _confidence(
    label_confidence: float, block_score: float, result: ValidationResult
) -> float:
    combined = label_confidence * block_score * result.confidence_factor
    return round(min(combined, 0.99), 4)


def _find_label_block(
    blocks: list[TextBlock], labels: list[str], vocabulary: Iterable[str] = ()
) -> tuple[TextBlock | None, float, str | None]:
    """best fuzzy label match, plus any inline value after it."""
    best: tuple[TextBlock | None, float, str | None] = (None, 0.0, None)

    for block in blocks:
        normalised = _normalise(block.text)
        if not normalised:
            continue

        for label in labels:
            target = _normalise(label)

            ratio = float(fuzz.ratio(normalised, target))
            if ratio > best[1] and ratio >= LABEL_MATCH_THRESHOLD:
                best = (block, ratio, None)

            # inline form only when the block is longer than the label
            if len(normalised) > len(target) + 1:
                prefix_ratio = float(fuzz.ratio(normalised[: len(target)], target))
                if prefix_ratio >= LABEL_MATCH_THRESHOLD and prefix_ratio > best[1]:
                    inline = _strip_label_prefix(block.text, target)
                    if inline and not _begins_with_label(inline, vocabulary):
                        best = (block, prefix_ratio, inline)

    return best


def _strip_label_prefix(text: str, target: str) -> str | None:
    """drop the leading label, keep the value."""
    consumed = 0
    seen = 0
    for index, char in enumerate(text):
        if char.isalnum():
            seen += 1
        if seen >= len(target):
            consumed = index + 1
            break
    remainder = text[consumed:].strip(" :;,.-\t")
    return remainder or None


def _candidates(
    label_block: TextBlock,
    blocks: list[TextBlock],
    direction: str,
    vocabulary: Iterable[str],
) -> list[TextBlock]:
    """blocks right of the label, then below it, nearest first."""
    label_box = label_block.box
    right: list[tuple[float, TextBlock]] = []
    below: list[tuple[float, TextBlock]] = []

    for block in blocks:
        if block.id == label_block.id:
            continue
        # another label is never a value
        if _is_any_label(block, vocabulary):
            continue

        box = block.box
        if _vertical_overlap(label_box, box) >= _MIN_VERTICAL_OVERLAP:
            gap = box.x - (label_box.x + label_box.w)
            if -0.01 <= gap <= _MAX_RIGHT_GAP:
                right.append((gap, block))
                continue

        if _horizontal_overlap(label_box, box) >= _MIN_HORIZONTAL_OVERLAP:
            gap = box.y - (label_box.y + label_box.h)
            # angled captures overlap slightly, so allow a negative gap; the
            # start-offset check keeps the label's own line out
            starts_lower = box.y > label_box.y + label_box.h * _MIN_LINE_OFFSET
            close_enough = (
                -label_box.h * _BELOW_OVERLAP_ALLOWANCE <= gap <= _MAX_BELOW_GAP
            )
            if starts_lower and close_enough:
                below.append((gap, block))

    right.sort(key=lambda pair: pair[0])
    below.sort(key=lambda pair: pair[0])

    if direction == "right":
        ordered = right
    elif direction == "below":
        ordered = below
    else:
        ordered = right + below

    return [block for _, block in ordered[:_MAX_CANDIDATES]]


def _wrapped_continuation(
    start: TextBlock, blocks: list[TextBlock], vocabulary: Iterable[str]
) -> list[TextBlock]:
    """lines a value wrapped onto, walking down until the next label."""
    found: list[TextBlock] = []
    current = start
    seen = {start.id}

    while True:
        nearest: tuple[float, TextBlock] | None = None
        for block in blocks:
            if block.id in seen:
                continue
            if _horizontal_overlap(current.box, block.box) < _MIN_HORIZONTAL_OVERLAP:
                continue
            gap = block.box.y - (current.box.y + current.box.h)
            if not -0.005 <= gap <= _MAX_BELOW_GAP:
                continue
            if nearest is None or gap < nearest[0]:
                nearest = (gap, block)

        if nearest is None or _is_any_label(nearest[1], vocabulary):
            return found

        found.append(nearest[1])
        seen.add(nearest[1].id)
        current = nearest[1]


def _begins_with_label(text: str, vocabulary: Iterable[str]) -> bool:
    """true if the text after a label is another label (a merged label row)."""
    normalised = _normalise(text)
    if not normalised:
        return False

    return any(
        float(fuzz.ratio(normalised[: len(target)], target)) >= LABEL_MATCH_THRESHOLD
        for target in (_normalise(label) for label in vocabulary)
        if target
    )


def _is_any_label(block: TextBlock, vocabulary: Iterable[str]) -> bool:
    """true if the block matches any label in this type's vocabulary."""
    normalised = _normalise(block.text)
    if not normalised:
        return False

    return any(
        float(fuzz.ratio(normalised, _normalise(label))) >= LABEL_MATCH_THRESHOLD
        for label in vocabulary
    )


def _normalise(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def _vertical_overlap(a: Box, b: Box) -> float:
    span = min(a.h, b.h)
    if span <= 0:
        return 0.0
    overlap = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
    return max(overlap, 0.0) / span


def _horizontal_overlap(a: Box, b: Box) -> float:
    span = min(a.w, b.w)
    if span <= 0:
        return 0.0
    overlap = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
    return max(overlap, 0.0) / span


# --- machine-readable zone --------------------------------------------------

_MRZ_CHARSET = re.compile(r"^[A-Z0-9<]+$")


def _find_mrz_lines(blocks: list[TextBlock]) -> list[tuple[TextBlock, str]]:
    """blocks that look like MRZ lines, top to bottom."""
    candidates: list[tuple[TextBlock, str]] = []
    for block in blocks:
        text = re.sub(r"\s+", "", block.text.upper())
        if len(text) < 25 or "<" not in text:
            continue
        if not _MRZ_CHARSET.match(text):
            continue
        candidates.append((block, text))

    candidates.sort(key=lambda pair: pair[0].box.y)

    td3 = [c for c in candidates if 42 <= len(c[1]) <= 46]
    if len(td3) >= 2:
        return td3[:2]

    td1 = [c for c in candidates if 28 <= len(c[1]) <= 32]
    if len(td1) >= 3:
        return td1[:3]

    return []


def _parse_mrz(
    lines: list[tuple[TextBlock, str]],
) -> tuple[dict[str, ExtractedField], str]:
    if len(lines) == 2:
        return _parse_td3(lines), "mrz_td3"
    return _parse_td1(lines), "mrz_td1"


def _mrz_field(
    value: str | None,
    block_ids: list[str],
    score: float,
    *,
    warning: str | None = None,
) -> ExtractedField:
    return ExtractedField(
        value=value,
        # check digits verify it, so only the OCR score counts
        confidence=round(min(score, 0.99), 4) if value else 0.0,
        source="mrz",
        warning=warning,
        block_ids=block_ids if value else [],
    )


def _parse_td3(lines: list[tuple[TextBlock, str]]) -> dict[str, ExtractedField]:
    (block1, l1), (block2, l2) = lines
    l1 = _pad(l1, 44)
    l2 = _pad(l2, 44)
    ids = [block1.id, block2.id]
    score = min(block1.score, block2.score)

    fields: dict[str, ExtractedField] = {}
    fields.update(_mrz_names(l1[5:44], [block1.id], block1.score))

    fields["id_number"] = _checked(
        l2[0:9].replace("<", ""), l2[0:9], l2[9], ids, score, "document number"
    )
    fields["nationality"] = _mrz_field(l2[10:13].replace("<", "") or None, ids, score)
    fields["birthdate"] = _checked_date(
        l2[13:19], l2[19], ids, score, prefer_past=True, label="date of birth"
    )
    fields["sex"] = _mrz_field(
        l2[20] if l2[20] in {"M", "F"} else None,
        ids,
        score,
        warning=None if l2[20] in {"M", "F"} else "MRZ sex marker unreadable",
    )
    fields["expiry"] = _checked_date(
        l2[21:27], l2[27], ids, score, prefer_past=False, label="date of expiry"
    )
    return fields


def _parse_td1(lines: list[tuple[TextBlock, str]]) -> dict[str, ExtractedField]:
    (block1, l1), (block2, l2), (block3, l3) = lines
    l1 = _pad(l1, 30)
    l2 = _pad(l2, 30)
    l3 = _pad(l3, 30)
    ids = [block1.id, block2.id, block3.id]
    score = min(block1.score, block2.score, block3.score)

    fields: dict[str, ExtractedField] = {}
    fields.update(_mrz_names(l3, [block3.id], block3.score))

    fields["id_number"] = _checked(
        l1[5:14].replace("<", ""), l1[5:14], l1[14], ids, score, "document number"
    )
    fields["birthdate"] = _checked_date(
        l2[0:6], l2[6], ids, score, prefer_past=True, label="date of birth"
    )
    fields["sex"] = _mrz_field(
        l2[7] if l2[7] in {"M", "F"} else None,
        ids,
        score,
        warning=None if l2[7] in {"M", "F"} else "MRZ sex marker unreadable",
    )
    fields["expiry"] = _checked_date(
        l2[8:14], l2[14], ids, score, prefer_past=False, label="date of expiry"
    )
    fields["nationality"] = _mrz_field(l2[15:18].replace("<", "") or None, ids, score)
    return fields


def _checked(
    value: str,
    checked_field: str,
    check_digit: str,
    ids: list[str],
    score: float,
    label: str,
) -> ExtractedField:
    if not value:
        return _mrz_field(None, ids, score, warning=f"MRZ {label} is empty")
    if not mrz_check_ok(checked_field, check_digit):
        return _mrz_field(
            None, ids, score, warning=f"MRZ {label} failed its check digit"
        )
    return _mrz_field(value, ids, score)


def _checked_date(
    raw: str,
    check_digit: str,
    ids: list[str],
    score: float,
    *,
    prefer_past: bool,
    label: str,
) -> ExtractedField:
    if not mrz_check_ok(raw, check_digit):
        return _mrz_field(
            None, ids, score, warning=f"MRZ {label} failed its check digit"
        )
    iso = mrz_date_to_iso(raw, prefer_past=prefer_past)
    if iso is None:
        return _mrz_field(None, ids, score, warning=f"MRZ {label} is not a valid date")
    return _mrz_field(iso, ids, score)


def _mrz_names(
    field: str, ids: list[str], score: float
) -> dict[str, ExtractedField]:
    """split SURNAME<<GIVEN<NAMES."""
    parts = field.split("<<", 1)
    surname = parts[0].replace("<", " ").strip()
    given = parts[1].replace("<", " ").strip() if len(parts) > 1 else ""
    given = re.sub(r"\s+", " ", given)

    return {
        "surname": _mrz_field(
            surname or None,
            ids,
            score,
            warning=None if surname else "MRZ surname is empty",
        ),
        "given_names": _mrz_field(
            given or None,
            ids,
            score,
            warning=None if given else "MRZ given names are empty",
        ),
    }


def _pad(line: str, width: int) -> str:
    """pad or trim to the nominal width."""
    return line[:width].ljust(width, "<")
