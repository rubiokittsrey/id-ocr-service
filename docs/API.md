# API guide: using the service from a frontend

This guide covers everything a frontend (web or mobile) needs to call the ID
OCR service: the endpoints, the request and response shapes, error handling,
and the recommended capture → scan → review flow, with copy-paste code.

To install and run the service, see [SETUP.md](SETUP.md).

> **The service speeds up data entry. It does not replace it.** Every scan
> returns a pre-filled form for a person to check. Values it is unsure of are
> flagged, and nothing it returns should be saved without a human confirming
> it. It does **not** detect fake, altered or photographed-from-a-screen IDs.

**Live, interactive docs:** with the service running, open
`http://localhost:8000/docs` (Swagger UI) or `/redoc`. The machine-readable
schema is at `/openapi.json`, which you can feed to an OpenAPI code generator.

---

## Contents

1. [At a glance](#at-a-glance)
2. [Connecting: direct vs. through your backend](#connecting-direct-vs-through-your-backend)
3. [Authentication](#authentication)
4. [CORS](#cors)
5. [Endpoints](#endpoints)
6. [The scan response](#the-scan-response)
7. [Errors](#errors)
8. [Recommended frontend flow](#recommended-frontend-flow)
9. [Code: TypeScript client](#code-typescript-client)
10. [Production setup: put your backend in front](#production-setup-put-your-backend-in-front)
11. [Field reference by ID type](#field-reference-by-id-type)

---

## At a glance

| | |
| --- | --- |
| **Base URL** | `http://localhost:8000` locally; whatever host you deploy to otherwise |
| **Auth** | Header `X-Service-Token: <OCR_SERVICE_TOKEN>` on every `/v1/*` call |
| **Request formats** | `multipart/form-data` (recommended) or JSON with base64 images |
| **Response format** | JSON, always |
| **Image formats** | JPEG, PNG, WebP, BMP, TIFF. **Not HEIC**: re-encode iPhone photos to JPEG first. |
| **Max image size** | 8 MiB per face by default (`OCR_MAX_UPLOAD_BYTES`) |
| **Typical latency** | About 1 s per face on a modern CPU, plus queueing under load |
| **State** | None. No sessions, no cookies, nothing stored between requests. |

| Method & path | Auth | Purpose |
| --- | --- | --- |
| `GET /healthz` | no | Liveness: the process is up |
| `GET /readyz` | no | Readiness: the OCR models are loaded and scans will work |
| `GET /v1/document-types` | yes | The ID types the service reads, and the fields of each |
| `POST /v1/scan` | yes | Scan an ID from a file upload (multipart) |
| `POST /v1/scan/base64` | yes | Scan an ID from base64 / `canvas.toDataURL()` output |

---

## Connecting: direct vs. through your backend

There are two ways to wire a frontend to this service:

```
Development / trusted LAN:    browser ──────────────────────────▶ OCR service

Production:                   browser ──▶ your backend ──────────▶ OCR service
                                          (holds the token,        (private network,
                                           checks the user)         not public)
```

**Direct** is the quickest way to build and test a UI. The browser calls the
service itself, which needs the token in your frontend code and the page's
origin in `OCR_CORS_ORIGINS`. **Anything in a browser bundle is public**, so
only do this on your own machine or a trusted network.

**Through your backend** is the production setup. The service has no user
accounts. It trusts anyone holding the token, so the token belongs on a
server. Your backend authenticates the user, forwards the images with the token
attached, and returns the JSON unchanged. The request and response shapes in
this guide are identical either way. Only the URL and the place the token lives
change. See [Production setup](#production-setup-put-your-backend-in-front)
for a ready-made Express proxy.

---

## Authentication

Every `/v1/*` request must carry the shared secret:

```http
X-Service-Token: dev-secret
```

The value must match `OCR_SERVICE_TOKEN` in the service's `.env` (`dev-secret`
in `.env.example`). A missing or wrong token gets:

```http
HTTP/1.1 401 Unauthorized
{"detail": "invalid service token"}
```

`/healthz` and `/readyz` need no token, so load balancers and the frontend's
startup check can call them freely.

---

## CORS

CORS only matters when a **browser** calls the service directly. Server-to-
server calls (your backend → this service) ignore it.

The allowed origins come from `OCR_CORS_ORIGINS`, a **JSON list** of exact
origins (scheme + host + port, no trailing slash):

```bash
# .env
OCR_CORS_ORIGINS=["http://localhost:5173","http://127.0.0.1:5173"]
```

| Your frontend runs on | Add this origin |
| --- | --- |
| Vite dev server | `http://localhost:5173` |
| Create React App / Next.js dev | `http://localhost:3000` |
| Angular dev server | `http://localhost:4200` |
| A phone on your Wi-Fi hitting your laptop | `http://<laptop-LAN-IP>:<port>`, and start the service with `HOST=0.0.0.0 ./run.sh` |
| Only your backend calls it (production) | `[]` |

The service allows the `GET` and `POST` methods and the `X-Service-Token` and
`Content-Type` headers. It sends no cookies (`allow_credentials` is off), so
don't set `credentials: "include"` on your requests. Restart the service after
changing the list.

---

## Endpoints

### `GET /healthz`: liveness

```json
200 {"status": "alive"}
```

Answers as soon as the process is up, even while models load and while scans
are running. Use it for "is the process alive" probes.

### `GET /readyz`: readiness

```json
200 {"status": "ready"}
503 {"detail": "models are still loading"}
```

Returns 503 for the first few seconds after startup. A frontend can poll it to
show "Scanner starting…" instead of failing the first scan.

### `GET /v1/document-types`: the catalog

The list of ID types the service can read, with every field each one returns,
in display order. **Build your type picker and review form from this response.
Don't hardcode field lists.** New types and fields then show up without a
frontend change, and your form can't drift out of step with what extraction
returns.

```bash
curl -H "X-Service-Token: dev-secret" http://localhost:8000/v1/document-types
```

```jsonc
{
  "default_id": "generic",
  "document_types": [
    {
      "id": "philhealth",                       // send this as document_type
      "label": "PhilHealth ID",                 // show this in the picker
      "description": "Philippine Health Insurance Corporation member card",
      "guidance": "Lay the card flat with the PhilHealth logo visible. The member number and every line under it must be in frame.",
      "has_back": false,                        // true → ask for a second photo
      "back_guidance": null,                    // shown when asking for the back
      "back_caption": null,                     // shown under the back photo
      "fields": [
        { "name": "full_name", "label": "Name", "required": true,
          "hint": "As printed: SURNAME, GIVEN NAMES", "side": "front" },
        { "name": "address", "label": "Address", "required": false,
          "hint": null, "side": "front" },
        { "name": "birthdate", "label": "Date of birth", "required": true,
          "hint": null, "side": "front" },
        { "name": "sex", "label": "Sex", "required": true,
          "hint": null, "side": "front" },
        { "name": "philhealth_pin", "label": "PhilHealth number (PIN)",
          "required": true, "hint": "12 digits, e.g. 18-201579227-3",
          "side": "front" }
      ]
    }
    // … drivers_license, philsys, generic
  ]
}
```

| Field | Meaning |
| --- | --- |
| `default_id` | The type used when a scan names none (`generic`) |
| `id` | The value to send as `document_type` |
| `label` / `description` | Display text for the picker |
| `guidance` | Instructions to show before capturing the front |
| `has_back` | Whether to also capture the back of the card |
| `back_guidance` / `back_caption` | Instructions for the back capture, and a note to show under it |
| `fields[]` | Every field the scan returns for this type, **in the order to display them** |
| `fields[].name` | Key into the scan response's `fields` object |
| `fields[].label` / `hint` | Input label and helper text |
| `fields[].required` | Whether the card always prints this. Optional fields may be legitimately blank. |
| `fields[].side` | `front` or `back`: which photo the value is printed on |

The catalog only changes when the service is redeployed, so fetch it once on
app load and cache it for the session.

### `POST /v1/scan`: scan from a file upload (recommended)

`multipart/form-data` with these parts:

| Part | Type | Required | Notes |
| --- | --- | --- | --- |
| `file` | file | **yes** | Photo of the front of the card |
| `document_type` | text | no | An `id` from the catalog. Defaults to `generic`. **Always send it.** The user should pick the type before capturing. |
| `file_back` | file | no | Photo of the back. Only for types with `has_back: true`. Sending it for any other type is a 400. |

```bash
curl -X POST http://localhost:8000/v1/scan \
  -H "X-Service-Token: dev-secret" \
  -F "file=@front.jpg" \
  -F "file_back=@back.jpg" \
  -F "document_type=drivers_license"
```

```ts
const body = new FormData();
body.append("file", frontBlob, "front.jpg");
body.append("document_type", "drivers_license");
if (backBlob) body.append("file_back", backBlob, "back.jpg");

const res = await fetch(`${BASE_URL}/v1/scan`, {
  method: "POST",
  headers: { "X-Service-Token": TOKEN }, // do NOT set Content-Type; the browser adds the boundary
  body,
});
```

Returns a [scan response](#the-scan-response).

### `POST /v1/scan/base64`: scan from base64

The same scan, for clients that already hold images as base64 strings, for
example from `canvas.toDataURL()` or a React Native camera library. Base64 is
about a third larger on the wire, so prefer multipart when you have a `Blob`.

```http
POST /v1/scan/base64
Content-Type: application/json
X-Service-Token: dev-secret

{
  "image": "data:image/jpeg;base64,/9j/4AAQSkZJRg…",
  "image_back": null,
  "document_type": "philhealth"
}
```

| Field | Required | Notes |
| --- | --- | --- |
| `image` | **yes** | Raw base64, or a full `data:` URL (the prefix is stripped) |
| `image_back` | no | Same format; only for types with `has_back: true` |
| `document_type` | no | Catalog `id`; `null` or omitted means `generic` |

Returns the same [scan response](#the-scan-response).

---

## The scan response

A scan always answers **HTTP 200 with one of two statuses**:

- `"ok"`: the photo was good enough to read, and `fields` holds the results.
- `"rejected"`: the photo of the **front** failed a quality check (too blurry,
  too much glare) and was not read at all. `quality.reasons` says why. This is
  a normal outcome, not an error: ask the user to retake the photo.

### A successful scan (`status: "ok"`)

Example from `POST /v1/scan` with `document_type=philhealth`. Values are
illustrative, and `blocks` is trimmed to one entry:

```jsonc
{
  "status": "ok",
  "document_type": "philhealth",          // echoes what you sent
  "document_label": "PhilHealth ID",
  "layout": "stacked",                    // how values were found; diagnostic
  "notes": [],                            // advisory codes about the whole card
  "quality": {
    "blur_score": 444.56, "glare_ratio": 0.0, "saturated_ratio": 0.0,
    "width": 1600, "height": 1010, "passed": true, "reasons": []
  },
  "back_quality": null,                   // set only when a back was sent
  "fields": {
    "full_name": {
      "value": "DELA CRUZ, JUAN SANTOS",
      "confidence": 0.95,
      "source": "ocr",
      "warning": null,
      "block_ids": ["b4"],
      "label_block_id": null,
      "side": "front"
    },
    "address":        { "value": "PUROK 1, POBLACION, SAN ISIDRO, SURIGAO DEL NORTE - 8403", "confidence": 0.94, "...": "…" },
    "birthdate":      { "value": "1990-01-15", "confidence": 0.98, "...": "…" },
    "sex":            { "value": "M",          "confidence": 0.98, "...": "…" },
    "philhealth_pin": { "value": "12-345678901-2", "confidence": 0.99, "...": "…" }
  },
  "blocks": [
    { "id": "b0", "text": "REPUBLIC OF THE PHILIPPINES", "score": 0.95,
      "box": { "x": 0.1075, "y": 0.0663, "w": 0.3869, "h": 0.0327,
               "polygon": [[0.1075,0.0663],[0.4944,0.0663],[0.4944,0.0990],[0.1075,0.0990]] } }
  ],
  "back_blocks": [],
  "timing_ms": { "preprocess": 12.9, "quality": 29.3, "ocr": 810.0, "extract": 0.5 }
}
```

### A rejected scan (`status: "rejected"`)

```json
{
  "status": "rejected",
  "document_type": "generic",
  "document_label": "Other / unknown ID",
  "quality": {
    "blur_score": 0.86, "glare_ratio": 0.0, "saturated_ratio": 0.0,
    "width": 1600, "height": 1010, "passed": false,
    "reasons": ["image_too_blurry"]
  },
  "back_quality": null,
  "fields": {}, "blocks": [], "back_blocks": [],
  "layout": null, "notes": [], "timing_ms": { "preprocess": 9.1, "quality": 30.2 }
}
```

### Top-level fields

| Field | Type | Meaning |
| --- | --- | --- |
| `status` | `"ok"` \| `"rejected"` | See above |
| `document_type` / `document_label` | string | The type the scan was read as, echoed back |
| `fields` | `{ [name]: ExtractedField }` | One entry per field the type declares, in catalog order. Empty when rejected. |
| `quality` | `Quality` | Measurements of the front photo |
| `back_quality` | `Quality` \| `null` | Measurements of the back photo, when one was sent |
| `notes` | string[] | Advisory codes about the card as a whole ([list](#note-codes)) |
| `blocks` | `TextBlock[]` | Every piece of text read from the front, with its position |
| `back_blocks` | `TextBlock[]` | The same for the back. Ids are prefixed `back-`. |
| `layout` | string \| `null` | How the values were found: `mrz_td3`, `mrz_td1`, `stacked` or `labels`. Diagnostic only. |
| `timing_ms` | `{ [stage]: ms }` | Per-stage timings, e.g. `preprocess`, `quality`, `ocr`, `extract`, `ocr_back`, `qr`. Diagnostic only. |

### `ExtractedField`: one value

| Field | Type | Meaning |
| --- | --- | --- |
| `value` | string \| `null` | The value, normalised (see [formats](#value-formats)). **`null` means nothing trustworthy was found. The service never guesses.** Show an empty input. |
| `confidence` | number 0–1 | How sure the service is. Below **0.85**, flag the field for the reviewer. |
| `source` | `"ocr"` \| `"mrz"` \| `"barcode"` | Where it came from: printed text, a passport-style MRZ, or the National ID's QR code. MRZ and QR values are check-digit/error-corrected and usually more reliable. |
| `warning` | string \| `null` | Human-readable explanation when something is off, e.g. `"the back of the card was not captured"`. **Show it next to the field.** |
| `block_ids` | string[] | The `blocks` (or `back_blocks`) this value was read from. Use it to highlight the value on the photo. Empty for QR-sourced and blank fields. |
| `label_block_id` | string \| `null` | The printed label the value was found next to, if any |
| `side` | `"front"` \| `"back"` | Which photo to show the reviewer for this field. `block_ids` index that side's blocks. |

**Every field the type declares is always present**, even when blank, so you
can render one input per catalog field and look each one up by `name`.

### `Quality`

| Field | Meaning |
| --- | --- |
| `passed` | `false` means the photo was rejected |
| `reasons` | Why: `image_too_blurry` and/or `too_much_glare` |
| `blur_score` | Sharpness (higher is sharper). Gate: `OCR_BLUR_THRESHOLD` |
| `glare_ratio` | Share of the photo covered by concentrated glare. Gate: `OCR_GLARE_THRESHOLD` |
| `saturated_ratio` | Raw share of blown-out pixels. Diagnostic only. |
| `width` / `height` | Pixel size the metrics were measured on |

Suggested retake messages:

| Reason | Tell the user |
| --- | --- |
| `image_too_blurry` | "The photo is blurry. Hold the phone steady and let it focus, then try again." |
| `too_much_glare` | "There's glare on the card. Tilt it away from the light or move out of direct light." |

### `TextBlock` and `Box`: drawing highlights on the photo

Each block is one piece of text the OCR found. Positions are **normalised to
0–1** of the image's width and height, so they work at whatever size you
display the photo. You never need to know the server's internal resolution.

```ts
// Position a highlight over an <img> of the photo you sent.
// Wrap the <img> in a position: relative container.
function highlightStyle(box: Box): React.CSSProperties {
  return {
    position: "absolute",
    left: `${box.x * 100}%`,
    top: `${box.y * 100}%`,
    width: `${box.w * 100}%`,
    height: `${box.h * 100}%`,
  };
}
```

`box.polygon` holds the four corners (clockwise from top-left) when you need
the exact rotated outline, for example on an SVG overlay with
`viewBox="0 0 1 1"`.

The coordinates match the image **after EXIF rotation**. If you send the
photo exactly as the browser displays it (e.g. re-encoded through a canvas, as
recommended below), the boxes line up.

### Note codes

Advisory observations in `notes`. None of them rejects the scan.

| Code | Meaning | Suggested UI |
| --- | --- | --- |
| `document_marker_missing` | The front shows none of the wording this ID type should have | "Check you picked the right ID type." |
| `back_marker_missing` | The back photo doesn't look like the back. Often the front was photographed twice. | "That looks like the front again. Retake the back?" |
| `back_image_rejected` | The back photo failed a quality check. Back fields are empty; front fields are fine. `back_quality.reasons` says why. | Offer to retake **only the back**, or let the reviewer type those fields. |
| `qr_read` | National ID: the QR code was read and its values used | Optional: "Verified against the QR code" badge on `source: "barcode"` fields. This means the QR and the print agree. It does **not** mean the card is genuine. |
| `qr_disagrees_with_print` | National ID: the QR and the printed text disagree on some field. The field holds the QR value, and its `warning` shows the printed one. | Draw the reviewer's attention to fields with warnings |
| `qr_value_rejected` | National ID: a QR value failed validation and was ignored | None needed |
| `qr_not_found` | National ID: no QR code could be read from the back | None needed. Fields fall back to printed text. |
| `qr_not_philsys` | National ID: a QR code was found but is not a PhilSys one | Possibly "Check this is a Philippine National ID" |
| `qr_payload_unsigned` | National ID: the QR carries no signature, which genuine ones always do | Flag for the reviewer |

Treat unknown codes as informational, since new ones may be added.

### Value formats

Values are normalised so the same card always produces the same string:

| Kind of field | Format | Example |
| --- | --- | --- |
| Dates (`birthdate`, `expiry`, `date_issued`) | ISO `YYYY-MM-DD` | `1990-01-15` |
| `sex` | `M`, `F` or `X` | `M` |
| `height_cm` | Whole centimetres, converted from the card's metres | `160` |
| `weight_kg` | Kilograms as printed | `57` |
| `blood_type` | ABO + Rh | `O+` |
| `philhealth_pin` | `NN-NNNNNNNNN-N` | `12-345678901-2` |
| `license_no` | `XNN-NN-NNNNNN` | `K07-24-001409` |
| `pcn` (National ID card number) | `NNNN-NNNN-NNNN-NNNN` | `3921-4408-7716-2085` |
| `emergency_phone` | Local form, digits only | `09171234567` |
| `organ_donation` | `WILL DONATE` / `WILL NOT DONATE` | |
| Names, addresses | Upper case, as printed | `DELA CRUZ` |

Names come back as printed. OCR on bold card fonts sometimes drops spaces
(`DELACRUZ`), which is one of the things the reviewer fixes.

---

## Errors

Errors are standard FastAPI JSON: `{"detail": "<message>"}`. A `rejected`
scan is **not** an error. It is a 200.

| Status | `detail` | Cause | What the frontend should do |
| --- | --- | --- | --- |
| 400 | `unknown document_type; expected one of [...]` | Stale or misspelled type id | Re-fetch the catalog. Your cached copy is out of date. |
| 400 | `<type> is captured front-only; no back is read` | Sent `file_back` for a type without `has_back` | Bug in the client: only send a back when `has_back` is true |
| 400 | `could not decode image: …` | Not an image, corrupt, or HEIC | Re-encode to JPEG on the client ([how](#preparing-images-on-the-client)) |
| 400 | `empty upload` | Zero-byte file | Retake |
| 400 | `image is not valid base64` | Base64 endpoint only | Bug in the client |
| 401 | `invalid service token` | Missing or wrong `X-Service-Token` | Configuration problem, not user-fixable |
| 413 | `image too large` / `back image too large` | Over `OCR_MAX_UPLOAD_BYTES` (8 MiB) | Downscale before sending; this should never happen if you resize |
| 422 | `[{"type": "missing", "loc": ["body", "file"], …}]` | Required part missing or wrong shape (`detail` is a list here) | Bug in the client |
| 503 | `models are still loading` | Service just started | Wait for `/readyz`, then retry |

Network failures (`fetch` throws) mean the service isn't reachable: it's down,
the URL is wrong, or a CORS problem. CORS failures look like network errors in
JavaScript, so check the browser console.

---

## Recommended frontend flow

```
 ┌─────────────┐   ┌────────────┐   ┌──────────────┐   ┌────────┐   ┌──────────┐
 │ 1. Load     │──▶│ 2. Pick ID │──▶│ 3. Capture   │──▶│ 4. Scan│──▶│ 5. Review│──▶ save
 │ catalog     │   │ type       │   │ front (+back)│   │        │   │ & confirm│
 └─────────────┘   └────────────┘   └──────────────┘   └───┬────┘   └──────────┘
                                          ▲                │ rejected
                                          └────────────────┘ → retake
```

### 1. On app load

- Poll `GET /readyz` until 200 (show "Scanner starting…" meanwhile).
- `GET /v1/document-types` once and keep the result.

### 2. Let the user choose the ID type *before* capturing

Show `label` and `description` for each entry in `document_types`. The type
decides which fields are read and how, so it can't be detected afterwards.
`generic` ("Other / unknown ID") is the fallback for anything else, including
passports, which it reads from the MRZ.

### 3. Capture

- Show the type's `guidance` text.
- Capture the front. If `has_back` is true, then capture the back too, showing
  `back_guidance`. Make the back skippable: the scan still works, and the
  back's fields come back empty with a warning.
- Resize and re-encode each photo to JPEG before upload. See
  [Preparing images](#preparing-images-on-the-client).

The simplest capture control works on every phone and needs no HTTPS:

```html
<input type="file" accept="image/*" capture="environment" />
```

It opens the phone's own camera app. (`getUserMedia` live preview also works,
but browsers only allow it on HTTPS or `localhost`.)

### 4. Scan and handle the outcome

Send both faces in **one** `POST /v1/scan`. Then:

| Outcome | Do this |
| --- | --- |
| `status: "rejected"` | Show the retake message for `quality.reasons` and go back to capturing the front |
| `notes` has `back_image_rejected` | Keep the front result. Offer to retake just the back (send both again) or continue and type the back's fields. |
| `notes` has `back_marker_missing` | Suggest the back photo is actually the front |
| `notes` has `document_marker_missing` | Suggest the wrong ID type may have been chosen |
| `status: "ok"` | Go to review |

### 5. Show the review form

Render **one input per entry in the catalog's `fields`, in that order**, and
pre-fill each from `response.fields[field.name].value`. Then mark each one:

| Condition | Treatment |
| --- | --- |
| `value === null` and `required` | "Not found, please type it." Must be filled before confirming. |
| `value === null` and not `required` | Blank, optional. The card may not print it. |
| `confidence < 0.85` | Highlight: "Low confidence, compare with the card." |
| `warning !== null` | Show the warning text under the input |
| otherwise | Pre-filled, normal styling |

Helpful extras:

- Show the photo beside the form. When a field is focused, switch to the
  photo for its `side` and highlight its `block_ids` (see
  [TextBlock and Box](#textblock-and-box-drawing-highlights-on-the-photo)).
- Show `source: "mrz"` / `"barcode"` values as machine-read.
- Let the user edit every field, and require an explicit "Confirm" click.

Save **what the reviewer confirmed**, not the raw scan response. Keep the
photos only if you have a deliberate reason to and somewhere secure to put
them. The service itself never stores them.

---

## Code: TypeScript client

A complete, dependency-free client. It works in any browser framework (React,
Vue, Svelte, Angular) and in React Native. Copy it into your project as
`ocrClient.ts`.

```ts
// ocrClient.ts: types mirror the service's app/schemas.py

export interface Box { x: number; y: number; w: number; h: number; polygon: [number, number][]; }
export interface TextBlock { id: string; text: string; score: number; box: Box; }

export interface Quality {
  blur_score: number;
  glare_ratio: number;
  saturated_ratio: number;
  width: number;
  height: number;
  passed: boolean;
  reasons: string[]; // "image_too_blurry" | "too_much_glare"
}

export type Side = "front" | "back";

export interface ExtractedField {
  value: string | null;
  confidence: number;
  source: "ocr" | "mrz" | "barcode";
  warning: string | null;
  block_ids: string[];
  label_block_id: string | null;
  side: Side;
}

export interface ScanResponse {
  status: "ok" | "rejected";
  quality: Quality;
  back_quality: Quality | null;
  blocks: TextBlock[];
  back_blocks: TextBlock[];
  fields: Record<string, ExtractedField>;
  document_type: string;
  document_label: string;
  layout: string | null;
  notes: string[];
  timing_ms: Record<string, number>;
}

export interface DocumentField { name: string; label: string; required: boolean; hint: string | null; side: Side; }

export interface DocumentType {
  id: string;
  label: string;
  description: string;
  guidance: string | null;
  has_back: boolean;
  back_guidance: string | null;
  back_caption: string | null;
  fields: DocumentField[];
}

export interface DocumentCatalog { document_types: DocumentType[]; default_id: string; }

// In production point BASE_URL at your own backend's proxy and drop the token.
// See "Production setup".
const BASE_URL = import.meta.env.VITE_OCR_BASE_URL ?? "http://localhost:8000";
const TOKEN = import.meta.env.VITE_OCR_SERVICE_TOKEN ?? "dev-secret"; // dev only!

export const REVIEW_CONFIDENCE_THRESHOLD = 0.85;

export class OcrError extends Error {
  constructor(message: string, readonly status?: number) { super(message); }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE_URL}${path}`, {
      ...init,
      headers: { "X-Service-Token": TOKEN, ...init.headers },
    });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new OcrError(`Could not reach the scanning service at ${BASE_URL}.`);
  }
  if (res.ok) return (await res.json()) as T;

  const messages: Record<number, string> = {
    400: "The service could not use that request. Reload and try again.",
    401: "The scanning service rejected this app's token.",
    413: "That image is too large. Try again.",
    503: "The scanner is still starting up. Try again in a moment.",
  };
  throw new OcrError(messages[res.status] ?? "The scan could not be completed.", res.status);
}

export async function waitUntilReady(timeoutMs = 30_000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      if ((await fetch(`${BASE_URL}/readyz`)).ok) return;
    } catch { /* not up yet */ }
    await new Promise((r) => setTimeout(r, 1000));
  }
  throw new OcrError("The scanning service did not become ready.");
}

export function fetchDocumentTypes(signal?: AbortSignal) {
  return request<DocumentCatalog>("/v1/document-types", { signal });
}

export function scan(
  documentType: string,
  front: Blob,
  back?: Blob | null,
  signal?: AbortSignal,
) {
  const body = new FormData();
  body.append("file", front, "front.jpg");
  body.append("document_type", documentType);
  if (back) body.append("file_back", back, "back.jpg");
  // No Content-Type header: the browser sets multipart/form-data with its boundary.
  return request<ScanResponse>("/v1/scan", { method: "POST", body, signal });
}

/** How the review form should treat one field. */
export function fieldState(spec: DocumentField, field: ExtractedField | undefined) {
  if (!field || field.value === null) return spec.required ? "missing" : "empty";
  if (field.confidence < REVIEW_CONFIDENCE_THRESHOLD || field.warning) return "flagged";
  return "ok";
}
```

> Not using Vite? Replace `import.meta.env.VITE_…` with your framework's
> equivalent (`process.env.NEXT_PUBLIC_…`, `process.env.REACT_APP_…`) or a
> plain constant.

### Preparing images on the client

Resize and re-encode every photo before upload. This:

- guarantees a JPEG. The service can't decode HEIC. iPhones usually convert
  to JPEG for file inputs, but re-encoding removes the doubt;
- applies EXIF rotation, so the image you upload is the one you display and
  highlight boxes line up;
- shrinks 5–12 MB phone photos to ~300 KB, which makes uploads much faster and
  keeps you far below the 8 MiB limit.

The service shrinks anything over 2000 px itself, so sending more gains
nothing. 1600 px at JPEG quality 0.8 is a good trade-off.

```ts
const MAX_LONG_EDGE = 1600;
const JPEG_QUALITY = 0.8;

export async function prepareImage(file: Blob): Promise<Blob> {
  // "from-image" applies the photo's EXIF rotation before drawing.
  const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  const scale = Math.min(1, MAX_LONG_EDGE / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  canvas.getContext("2d")!.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  return new Promise((resolve, reject) =>
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("encode failed"))), "image/jpeg", JPEG_QUALITY),
  );
}
```

### Putting it together (React)

```tsx
import { useEffect, useState } from "react";
import { fetchDocumentTypes, scan, prepareImage, fieldState,
         type DocumentCatalog, type ScanResponse } from "./ocrClient";

export function ScanPage() {
  const [catalog, setCatalog] = useState<DocumentCatalog>();
  const [typeId, setTypeId] = useState<string>();
  const [front, setFront] = useState<Blob | null>(null);
  const [back, setBack] = useState<Blob | null>(null);
  const [result, setResult] = useState<ScanResponse>();
  const [values, setValues] = useState<Record<string, string>>({});
  const [error, setError] = useState<string>();

  useEffect(() => { fetchDocumentTypes().then(setCatalog, (e) => setError(e.message)); }, []);
  const type = catalog?.document_types.find((t) => t.id === typeId);

  async function onScan() {
    if (!type || !front) return;
    setError(undefined);
    try {
      const res = await scan(type.id, front, type.has_back ? back : null);
      if (res.status === "rejected") {
        setError(res.quality.reasons.includes("too_much_glare")
          ? "There's glare on the card. Tilt it away from the light and retake."
          : "The photo is blurry. Hold steady and retake.");
        return;
      }
      setResult(res);
      setValues(Object.fromEntries(type.fields.map((f) => [f.name, res.fields[f.name]?.value ?? ""])));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const pick = (set: (b: Blob) => void) => async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) set(await prepareImage(file));
  };

  if (!catalog) return <p>{error ?? "Loading…"}</p>;

  return (
    <div>
      <select value={typeId ?? ""} onChange={(e) => setTypeId(e.target.value)}>
        <option value="" disabled>Choose the ID type</option>
        {catalog.document_types.map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
      </select>

      {type && (
        <>
          <p>{type.guidance}</p>
          <label>Front <input type="file" accept="image/*" capture="environment" onChange={pick(setFront)} /></label>
          {type.has_back && (
            <label>Back (optional) <input type="file" accept="image/*" capture="environment" onChange={pick(setBack)} /></label>
          )}
          <button disabled={!front} onClick={onScan}>Scan</button>
        </>
      )}

      {error && <p role="alert">{error}</p>}

      {result && type && (
        <form onSubmit={(e) => { e.preventDefault(); /* save `values`: the reviewed data */ }}>
          {result.notes.includes("document_marker_missing") && <p>Check you picked the right ID type.</p>}
          {result.notes.includes("back_image_rejected") && <p>The back photo couldn't be read. Retake it or type those fields.</p>}
          {type.fields.map((spec) => {
            const field = result.fields[spec.name];
            const state = fieldState(spec, field);
            return (
              <label key={spec.name} data-state={state}>
                {spec.label}{spec.required && " *"}
                <input
                  value={values[spec.name] ?? ""}
                  placeholder={spec.hint ?? ""}
                  required={spec.required}
                  onChange={(e) => setValues({ ...values, [spec.name]: e.target.value })}
                />
                {state === "missing" && <small>Not found. Please type it from the card.</small>}
                {state === "flagged" && <small>{field?.warning ?? "Low confidence. Compare with the card."}</small>}
              </label>
            );
          })}
          <button type="submit">Confirm</button>
        </form>
      )}
    </div>
  );
}
```

The original `ocr-demo` frontend is a fuller reference implementation of this
flow, with step-by-step capture, the photo overlay, and field focus →
highlight. See its `src/lib/api.ts`, `src/lib/capture.ts` and
`src/components/ReviewStep.tsx`.

---

## Production setup: put your backend in front

In production, keep this service on a private network and let your own
backend call it. The browser then talks only to your backend, with your normal
user authentication, and never sees the service token.

A minimal **Express** proxy (Node 18+, no extra packages) that passes requests
and responses through unchanged:

```js
// server.js
import express from "express";

const OCR_URL = process.env.OCR_URL ?? "http://127.0.0.1:8000";
const OCR_TOKEN = process.env.OCR_SERVICE_TOKEN; // same value as the service's .env
const app = express();

// Replace with your real auth (session, JWT, …). Never proxy unauthenticated users.
function requireUser(req, res, next) { /* … */ next(); }

// Catalog: cacheable for the whole session.
app.get("/api/ocr/document-types", requireUser, async (req, res) => {
  const r = await fetch(`${OCR_URL}/v1/document-types`, {
    headers: { "X-Service-Token": OCR_TOKEN },
  });
  res.status(r.status).type("application/json").send(await r.text());
});

// Scan: forward the multipart body untouched. 20 MB covers two 8 MiB photos.
app.post(
  "/api/ocr/scan",
  requireUser,
  express.raw({ type: "multipart/form-data", limit: "20mb" }),
  async (req, res) => {
    try {
      const r = await fetch(`${OCR_URL}/v1/scan`, {
        method: "POST",
        headers: {
          "Content-Type": req.headers["content-type"], // keeps the multipart boundary
          "X-Service-Token": OCR_TOKEN,
        },
        body: req.body,
        signal: AbortSignal.timeout(60_000),
      });
      res.status(r.status).type("application/json").send(await r.text());
    } catch {
      res.status(502).json({ detail: "scanning service unavailable" });
    }
  },
);

app.listen(3000);
```

Then in the frontend client set `BASE_URL` to your backend and adjust the
paths (`/api/ocr/scan`, `/api/ocr/document-types`). Drop the `X-Service-Token`
header there; your backend adds it. Set `OCR_CORS_ORIGINS=[]` on the service,
since no browser calls it any more.

The same pattern works in any server language: forward the body and
`Content-Type` as-is, add `X-Service-Token`, and relay the status and JSON
back.

---

## Field reference by ID type

Field names as they appear in the catalog and in `fields`, in display order.
`?` marks an optional field (`required: false`). **The live catalog is
authoritative**; this table is a snapshot.

| `document_type` | Label | Back? | Fields (front) | Fields (back) |
| --- | --- | --- | --- | --- |
| `philhealth` | PhilHealth ID | no | `full_name`, `address?`, `birthdate`, `sex`, `philhealth_pin` | — |
| `drivers_license` | Driver's License | yes | `first_name`, `middle_name?`, `last_name`, `address?`, `birthdate`, `sex`, `nationality`, `height_cm?`, `weight_kg?`, `blood_type?`, `license_no`, `expiry`, `agency_code`, `eyes_color?`, `dl_codes`, `conditions` | `emergency_name?`, `emergency_address?`, `emergency_phone?`, `serial_number`, `organ_donation?` |
| `philsys` | Philippine National ID | yes (+ QR) | `given_names`, `middle_name?`, `last_name`, `suffix?`, `address?`, `birthdate`, `pcn` | `place_of_birth`, `sex`, `blood_type?`, `date_issued`, `marital_status?` |
| `generic` | Other / unknown ID (incl. passports via MRZ) | no | `given_names`, `middle_name?`, `surname`, `address?`, `birthdate`, `sex`, `nationality?`, `id_number`, `expiry?` | — |

Note on the catalog's display order: within the full `fields` list, back fields
are interleaved with front ones (e.g. the licence's emergency contact comes
right after `blood_type`), because every type follows one canonical record
order. Render in the order the catalog gives, and use each field's `side` to
know which photo it belongs to.

Type-specific behaviour worth knowing in the UI:

- **Driver's licence:** the card prints the name on one line. The service
  splits it into last / first / middle and caps the given-name parts at
  confidence 0.5, so they are always flagged for the reviewer to confirm the
  split.
- **National ID:** when the back is sent, its QR code is decoded and overrides
  the printed name, suffix, birth date, sex, place of birth, card number and
  date of issue (`source: "barcode"`). Address, blood type and marital status
  always come from the print. The QR is **not** signature-verified: it proves the two
  faces agree, not that the card is genuine. The 16-digit `pcn` is the *card*
  number. The service deliberately never reads the 12-digit PhilSys Number.
- **Generic:** if a passport-style MRZ is found, its check-digit-verified values
  are used (`source: "mrz"`, `layout: "mrz_td3"` or `"mrz_td1"`).

How extraction works in detail, and how to add a new ID type:
[HOW-IT-WORKS.md](HOW-IT-WORKS.md).
