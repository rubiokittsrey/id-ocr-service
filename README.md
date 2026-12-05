# ID OCR Service

A self-contained HTTP service that reads Philippine ID cards (and passports via
their MRZ) from a photo and returns structured, validated fields for a human to
review.

**Image in, structured fields out.** FastAPI + RapidOCR, CPU only, no GPU, no
database, no cloud calls. Images never leave the machine and are never stored.

> The service speeds up data entry. It does not replace it. Every scan returns
> a pre-filled, editable form. Low-confidence fields are flagged, and a person
> confirms before anything is saved. There is no fake-ID, screen-replay or
> tamper detection.

| Supported ID | `document_type` | Sides |
| --- | --- | --- |
| PhilHealth ID | `philhealth` | front |
| LTO Driver's License | `drivers_license` | front + back |
| Philippine National ID (PhilSys) | `philsys` | front + back, incl. QR code |
| Anything else, incl. passports (MRZ) | `generic` | front |

## Documentation

| Guide | Read it to |
| --- | --- |
| **[docs/SETUP.md](docs/SETUP.md)** | Install requirements, configure, run, test and deploy the service |
| **[docs/API.md](docs/API.md)** | Call it from a frontend: endpoints, request/response shapes, errors, the recommended UI flow, and copy-paste TypeScript/React/Express code |
| [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md) | Understand the extraction, add an ID type, and what to do before real use |

With the service running, interactive API docs are at
**http://localhost:8000/docs**.

## Quick start

Needs **Python 3.13** (exactly) and, ideally, [uv](https://docs.astral.sh/uv/).
Full details, including plain-pip and Windows instructions, are in
[docs/SETUP.md](docs/SETUP.md).

```bash
uv venv --python 3.13
uv pip install -r requirements-dev.txt
uv pip uninstall opencv-python                                   # see SETUP.md for why
uv pip install --reinstall --no-deps opencv-python-headless==4.10.0.84
cp .env.example .env
.venv/bin/python samples/make_samples.py                         # synthetic test IDs

./run.sh                                                          # http://localhost:8000
```

Check it, in a second terminal:

```bash
./verify.sh                       # end-to-end checks against the running server
.venv/bin/python -m pytest        # full test suite, no server needed
```

Scan something:

```bash
curl -H "X-Service-Token: dev-secret" \
  -F file=@samples/philhealth.jpg -F document_type=philhealth \
  http://localhost:8000/v1/scan
```

## API in one table

| Method & path | Auth | Purpose |
| --- | --- | --- |
| `GET /healthz` | — | Liveness |
| `GET /readyz` | — | Readiness (models loaded) |
| `GET /v1/document-types` | token | Supported ID types and their fields |
| `POST /v1/scan` | token | Scan from multipart upload: `file`, `document_type`, optional `file_back` |
| `POST /v1/scan/base64` | token | Same, from base64 / data URLs |

Auth is a shared secret in the `X-Service-Token` header. In production, call
the service from your own backend, not from browser code. See
[docs/API.md](docs/API.md#connecting-direct-vs-through-your-backend).
