#!/usr/bin/env bash
# end-to-end checks against a running server. needs curl and jq.
#
#   ./run.sh        # one terminal
#   ./verify.sh     # another. HOST, OCR_SERVICE_TOKEN and SAMPLES override defaults.

set -uo pipefail

HOST=${HOST:-localhost:8000}
TOKEN=${OCR_SERVICE_TOKEN:-dev-secret}
SAMPLES=${SAMPLES:-samples}
fails=0

check() {
  local label=$1 expected=$2 actual=$3
  if [[ "$actual" == "$expected" ]]; then
    printf '  ok   %-46s %s\n' "$label" "$actual"
  else
    printf '  FAIL %-46s got %s, want %s\n' "$label" "$actual" "$expected"
    fails=$((fails + 1))
  fi
}

echo "readiness"
check "/readyz reports ready" "ready" \
  "$(curl -s "$HOST/readyz" | jq -r '.status')"
check "/healthz reports alive" "alive" \
  "$(curl -s "$HOST/healthz" | jq -r '.status')"

echo "auth"
check "missing token is rejected" "401" \
  "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$HOST/v1/scan" \
      -F "file=@$SAMPLES/good.jpg")"
check "wrong token is rejected" "401" \
  "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$HOST/v1/scan" \
      -H "X-Service-Token: wrong" -F "file=@$SAMPLES/good.jpg")"

echo "extraction"
good=$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
  -F "file=@$SAMPLES/good.jpg")
check "good capture is accepted" "ok" "$(jq -r '.status' <<<"$good")"
check "surname is extracted" "DELA CRUZ" \
  "$(jq -r '.fields.surname.value' <<<"$good")"
check "coordinates are normalised" "true" \
  "$(jq '[.blocks[].box | .x, .y, (.x+.w), (.y+.h)] | all(. >= 0 and . <= 1.000001)' \
      <<<"$good")"

echo "quality gate"
check "blurry capture is rejected" "rejected" \
  "$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
      -F "file=@$SAMPLES/blurry.jpg" | jq -r '.status')"
check "blur reason is reported" "image_too_blurry" \
  "$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
      -F "file=@$SAMPLES/blurry.jpg" | jq -r '.quality.reasons[0]')"

echo "exif"
check "rotated iPhone photo extracts" "DELA CRUZ" \
  "$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
      -F "file=@$SAMPLES/rotated.jpg" | jq -r '.fields.surname.value')"

echo "mrz"
# no document_type sent, so this runs as generic
check "MRZ layout is detected" "mrz_td3" \
  "$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
      -F "file=@$SAMPLES/mrz.jpg" | jq -r '.layout')"

echo "document types"
catalog=$(curl -s "$HOST/v1/document-types" -H "X-Service-Token: $TOKEN")
check "catalog says the licence is captured twice" "true" \
  "$(jq '.document_types[] | select(.id=="drivers_license") | .has_back' <<<"$catalog")"
check "catalog lists the licence" "Driver's License" \
  "$(jq -r '.document_types[] | select(.id=="drivers_license") | .label' <<<"$catalog")"
check "catalog lists philhealth" "PhilHealth ID" \
  "$(jq -r '.document_types[] | select(.id=="philhealth") | .label' <<<"$catalog")"
check "catalog lists the national ID" "Philippine National ID" \
  "$(jq -r '.document_types[] | select(.id=="philsys") | .label' <<<"$catalog")"
check "catalog says the national ID is captured twice" "true" \
  "$(jq '.document_types[] | select(.id=="philsys") | .has_back' <<<"$catalog")"
# canonical order: the name leads, the PIN (no slot) follows
check "catalog answers in the canonical order" "full_name" \
  "$(jq -r '.document_types[] | select(.id=="philhealth") | .fields[0].name' \
      <<<"$catalog")"
check "catalog still names the card's own fields" "true" \
  "$(jq '[.document_types[] | select(.id=="philhealth") | .fields[].name]
         | index("philhealth_pin") != null' <<<"$catalog")"
check "catalog needs the token" "401" \
  "$(curl -s -o /dev/null -w '%{http_code}' "$HOST/v1/document-types")"

philhealth=$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
  -F "file=@$SAMPLES/good.jpg" -F "document_type=philhealth")
check "declared type is echoed back" "philhealth" \
  "$(jq -r '.document_type' <<<"$philhealth")"
# only the declared type's fields come back
check "response carries only that type's fields" "false" \
  "$(jq 'has("fields") and (.fields | has("surname"))' <<<"$philhealth")"
card=$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
  -F "file=@$SAMPLES/philhealth.jpg" -F "document_type=philhealth")
check "philhealth PIN is extracted" "18-201579227-3" \
  "$(jq -r '.fields.philhealth_pin.value' <<<"$card")"
check "philhealth birthdate is extracted" "2001-05-10" \
  "$(jq -r '.fields.birthdate.value' <<<"$card")"
# no labels on this card, so this must come from the stack
check "the label-free stack is used" "stacked" "$(jq -r '.layout' <<<"$card")"
check "sex is split off the birthdate line" "M" \
  "$(jq -r '.fields.sex.value' <<<"$card")"
check "the wrapped address keeps both lines" "true" \
  "$(jq '.fields.address.value | (contains("SURIGAO") and contains("8403"))' \
      <<<"$card")"
check "the card's own wording is recognised" "0" \
  "$(jq '.notes | length' <<<"$card")"
# the wrong type gets a note
check "a mismatched type is flagged" "document_marker_missing" \
  "$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
      -F "file=@$SAMPLES/good.jpg" -F "document_type=philhealth" \
      | jq -r '.notes[0]')"
echo "driver's license"
licence=$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
  -F "file=@$SAMPLES/drivers_license.jpg" -F "document_type=drivers_license")
check "licence number is extracted" "N02-24-123456" \
  "$(jq -r '.fields.license_no.value' <<<"$licence")"
check "expiration date is extracted" "2028-03-14" \
  "$(jq -r '.fields.expiry.value' <<<"$licence")"
check "agency code is extracted" "N02" \
  "$(jq -r '.fields.agency_code.value' <<<"$licence")"
check "DL codes are extracted" "A,A1,B,B1,B2" \
  "$(jq -r '.fields.dl_codes.value' <<<"$licence")"
check "conditions are extracted" "NONE" \
  "$(jq -r '.fields.conditions.value' <<<"$licence")"
# labels sit above values; anchoring rightward would read "Sex"
check "a value below its label is read" "PHL" \
  "$(jq -r '.fields.nationality.value' <<<"$licence")"
check "height is answered in centimetres" "172" \
  "$(jq -r '.fields.height_cm.value' <<<"$licence")"
check "blood type keeps its Rh sign" "O+" \
  "$(jq -r '.fields.blood_type.value' <<<"$licence")"
check "the wrapped address keeps both lines" "true" \
  "$(jq '.fields.address.value | (contains("MABINI") and contains("1109"))' \
      <<<"$licence")"
check "the card's own wording is recognised" "0" \
  "$(jq '.notes | length' <<<"$licence")"

echo "both faces"
two=$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
  -F "file=@$SAMPLES/drivers_license.jpg" \
  -F "file_back=@$SAMPLES/drivers_license_back.jpg" \
  -F "document_type=drivers_license")
check "one record covers both captures" "true" \
  "$(jq '(.fields.license_no.value == "N02-24-123456") and
         (.fields.serial_number.value == "512340987")' <<<"$two")"
check "each field says which face it came from" "back" \
  "$(jq -r '.fields.serial_number.side' <<<"$two")"
# sideways, so found by its wording
check "the donor line is found without a label" "WILL NOT DONATE" \
  "$(jq -r '.fields.organ_donation.value' <<<"$two")"
check "the emergency contact is read inline" "09171234567" \
  "$(jq -r '.fields.emergency_phone.value' <<<"$two")"
check "block ids are unique across the pair" "true" \
  "$(jq '[.blocks[].id] + [.back_blocks[].id] | (length == (unique | length))' \
      <<<"$two")"

# a bad back never costs a good front
blurback=$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
  -F "file=@$SAMPLES/drivers_license.jpg" -F "file_back=@$SAMPLES/blurry.jpg" \
  -F "document_type=drivers_license")
check "an unreadable back does not reject the scan" "ok" \
  "$(jq -r '.status' <<<"$blurback")"
check "the unreadable back is reported" "back_image_rejected" \
  "$(jq -r '.notes[0]' <<<"$blurback")"
check "the front survives it" "N02-24-123456" \
  "$(jq -r '.fields.license_no.value' <<<"$blurback")"
check "the same face captured twice is flagged" "true" \
  "$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
      -F "file=@$SAMPLES/drivers_license.jpg" \
      -F "file_back=@$SAMPLES/drivers_license.jpg" \
      -F "document_type=drivers_license" \
      | jq '.notes | index("back_marker_missing") != null')"
check "a back sent for a front-only type is refused" "400" \
  "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$HOST/v1/scan" \
      -H "X-Service-Token: $TOKEN" -F "file=@$SAMPLES/philhealth.jpg" \
      -F "file_back=@$SAMPLES/good.jpg" -F "document_type=philhealth")"
# a two-sided type can still be scanned front-only
check "a front-only scan declares the back fields" "the back of the card was not captured" \
  "$(jq -r '.fields.serial_number.warning' <<<"$licence")"

echo "national ID"
philsys=$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
  -F "file=@$SAMPLES/philsys.jpg" -F "document_type=philsys")
# unlabelled; found by its shape
check "card number is extracted" "3921-4408-7716-2085" \
  "$(jq -r '.fields.pcn.value' <<<"$philsys")"
check "card number came from the print" "ocr" \
  "$(jq -r '.fields.pcn.source' <<<"$philsys")"
check "birthdate is extracted" "1990-03-14" \
  "$(jq -r '.fields.birthdate.value' <<<"$philsys")"
check "address survives its wrap" "true" \
  "$(jq '(.fields.address.value | test("MABINI")) and
         (.fields.address.value | test("QUEZON"))' <<<"$philsys")"
check "front-only scan claims nothing about a QR" "0" \
  "$(jq '[.notes[] | select(startswith("qr"))] | length' <<<"$philsys")"

echo "national ID QR"
philsysqr=$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
  -F "file=@$SAMPLES/philsys.jpg" \
  -F "file_back=@$SAMPLES/philsys_back.jpg" \
  -F "document_type=philsys")
check "the QR is read" "true" \
  "$(jq '.notes | index("qr_read") != null' <<<"$philsysqr")"
# the back's QR overrides the front's print
check "the QR supplies the front's fields" "barcode" \
  "$(jq -r '.fields.pcn.source' <<<"$philsysqr")"
check "the QR repairs what OCR lost" "JUAN ANTONIO" \
  "$(jq -r '.fields.given_names.value' <<<"$philsysqr")"
check "print and payload agree on this card" "true" \
  "$(jq '.notes | index("qr_disagrees_with_print") == null' <<<"$philsysqr")"
# not in the payload, so these stay with the print
check "blood type stays with the print" "ocr" \
  "$(jq -r '.fields.blood_type.source' <<<"$philsysqr")"
check "marital status is read" "SINGLE" \
  "$(jq -r '.fields.marital_status.value' <<<"$philsysqr")"
check "a QR field points at the face that prints it" "front" \
  "$(jq -r '.fields.pcn.side' <<<"$philsysqr")"
# no readable QR costs the payload, never the scan
noqr=$(curl -s -X POST "$HOST/v1/scan" -H "X-Service-Token: $TOKEN" \
  -F "file=@$SAMPLES/philsys.jpg" \
  -F "file_back=@$SAMPLES/drivers_license_back.jpg" \
  -F "document_type=philsys")
check "an unreadable QR is reported, not guessed at" "true" \
  "$(jq '.notes | index("qr_not_found") != null' <<<"$noqr")"
check "and the front is untouched by it" "3921-4408-7716-2085" \
  "$(jq -r '.fields.pcn.value' <<<"$noqr")"

check "unknown type is rejected" "400" \
  "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$HOST/v1/scan" \
      -H "X-Service-Token: $TOKEN" -F "file=@$SAMPLES/good.jpg" \
      -F "document_type=nonsense")"

# 10 concurrent scans must not stall /healthz; if it does, inference is on the event loop
echo "concurrency"
for _ in $(seq 10); do
  curl -s -o /dev/null -X POST "$HOST/v1/scan" \
    -H "X-Service-Token: $TOKEN" -F "file=@$SAMPLES/good.jpg" &
done

sleep 0.3
start=$(python3 -c 'import time; print(time.time())')
curl -s -o /dev/null "$HOST/healthz"
elapsed=$(python3 -c "import time; print(f'{(time.time()-$start)*1000:.0f}')")
wait

if (( elapsed < 500 )); then
  printf '  ok   %-46s %sms under load\n' "/healthz stays responsive" "$elapsed"
else
  printf '  FAIL %-46s %sms — inference is blocking the loop\n' \
    "/healthz stays responsive" "$elapsed"
  fails=$((fails + 1))
fi

echo
if (( fails == 0 )); then
  echo "all checks passed"
else
  echo "$fails check(s) failed"
fi
exit $(( fails > 0 ))
