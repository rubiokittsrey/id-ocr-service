# Setup guide

How to install, configure, run and check the ID OCR service on a fresh machine.
To call it from a frontend once it is running, see [API.md](API.md).

The whole install is a one-time job of about 5 minutes, most of it downloading
Python packages. If you already have Python 3.13, skip to
[Quick start](#quick-start).

---

## 1. What your machine needs

| | Requirement | Notes |
| --- | --- | --- |
| **OS** | macOS (tested), Linux, or Windows **via WSL2** | `run.sh` and `verify.sh` are bash scripts. On native Windows the server can be started by hand ([see below](#native-windows-without-wsl)), but those two scripts do not run. |
| **CPU** | Any x86-64 or ARM64 (Apple Silicon, Graviton), **4+ cores recommended** | OCR runs on the CPU through ONNX Runtime. **No GPU is needed.** The defaults run 2 scans at once × 2 threads each, which is 4 cores. |
| **RAM** | 4 GB+ free recommended | The OCR models are loaded into memory once, at startup, and stay there. |
| **Disk** | ~400 MB | About 350 MB is the Python environment (`.venv/`). |
| **Network** | Only while installing | The OCR models (~16 MB) ship inside the `rapidocr-onnxruntime` package. Nothing is downloaded at runtime, and no image leaves the machine. |

## 2. What to download and install

| Tool | Version | Where to get it | Needed for |
| --- | --- | --- | --- |
| **Python** | **3.13** exactly | [python.org/downloads](https://www.python.org/downloads/) · macOS: `brew install python@3.13` · or let **uv** install it for you (below) | Running the service |
| **uv** *(recommended, optional)* | any recent | [docs.astral.sh/uv](https://docs.astral.sh/uv/getting-started/installation/) · macOS: `brew install uv` · Linux/macOS: `curl -LsSf https://astral.sh/uv/install.sh \| sh` | A much faster `pip` + `venv` that can also download Python 3.13 itself |
| **Git** | any | [git-scm.com/downloads](https://git-scm.com/downloads) · macOS: `xcode-select --install` | Getting the code |
| **curl** and **jq** | any | curl is preinstalled on macOS and most Linux. jq: [jqlang.org/download](https://jqlang.org/download/) · `brew install jq` · `sudo apt install jq` | Only for `verify.sh` |

### Why Python 3.13, and not something newer or older

ONNX Runtime and the pinned OpenCV publish no wheels for 3.14 yet, so
`pip install` fails there or tries to compile from source. Older than 3.13 is
not supported either: the code and its lint config target 3.13.

If your system Python is a different version, install 3.13 **alongside** it.
You do not need to replace it. Check what you have with:

```bash
python3.13 --version     # should print Python 3.13.x
```

### Extra packages on Linux

```bash
# Debian / Ubuntu
sudo apt install python3.13 python3.13-venv jq fonts-dejavu-core
```

On older Ubuntu releases `python3.13` may need the
[deadsnakes PPA](https://launchpad.net/~deadsnakes/+archive/ubuntu/ppa);
`uv python install 3.13` is the simpler route. The DejaVu fonts are only used by
`samples/make_samples.py` to draw its synthetic test IDs. macOS uses its
built-in Arial instead.

The OpenCV build used here is the *headless* one, so no `libGL` or other GUI
libraries are needed, even on a minimal server image.

### Windows

Install [WSL2](https://learn.microsoft.com/windows/wsl/install) with Ubuntu,
then follow the Linux instructions inside it. `localhost` in your Windows
browser still reaches the service.

### Python packages (installed in step 4, listed here for reference)

`requirements.txt` holds everything the service needs at runtime, pinned to
exact versions:

| Package | Version | What it does here |
| --- | --- | --- |
| `fastapi` | 0.115.6 | The HTTP framework |
| `uvicorn[standard]` | 0.34.0 | The server that runs it |
| `python-multipart` | 0.0.20 | Parses `multipart/form-data` image uploads |
| `pydantic`, `pydantic-settings` | 2.10.4, 2.7.0 | Request/response models, and settings from `.env` |
| `rapidocr-onnxruntime` | 1.4.4 | The OCR engine (PP-OCR models on ONNX Runtime), models included |
| `opencv-python-headless` | 4.10.0.84 | Image resizing and the blur/glare quality checks |
| `numpy` | 2.5.2 | Image arrays |
| `pillow` | 11.1.0 | Image decoding, including phone EXIF rotation |
| `rapidfuzz` | 3.11.0 | Fuzzy matching of printed field labels |
| `zxing-cpp` | 3.1.1 | Reads the QR code on the back of the Philippine National ID |

`requirements-dev.txt` adds `pytest`, `httpx` and `ruff`, for the tests and the
linter. Skip it on a production server.

---

## 3. Get the code

```bash
git clone <this repository's URL> id-ocr-service
cd id-ocr-service
```

Every command from here on runs **from inside this folder**.

## 4. Create the Python environment and install packages

Pick one of the two routes.

### Route A: with uv (recommended)

uv downloads Python 3.13 itself if you don't have it.

```bash
uv venv --python 3.13
uv pip install -r requirements-dev.txt        # or requirements.txt on a server

# Swap the GUI build of OpenCV for the headless one (see the note below).
uv pip uninstall opencv-python
uv pip install --reinstall --no-deps opencv-python-headless==4.10.0.84
```

### Route B: with plain pip

```bash
python3.13 -m venv .venv
source .venv/bin/activate              # native Windows: .venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements-dev.txt    # or requirements.txt on a server

# Swap the GUI build of OpenCV for the headless one (see the note below).
pip uninstall -y opencv-python
pip install --force-reinstall --no-deps opencv-python-headless==4.10.0.84
```

> **Why the OpenCV swap?** `rapidocr-onnxruntime` depends on `opencv-python`,
> the GUI build, which needs `libGL` and fails to import on servers that lack it.
> Both builds provide the same `cv2` module and only one may be installed, so
> the GUI one is removed and the headless one put back. **Don't skip this**:
> without it the service works on a desktop and then fails on a server with
> `ImportError: libGL.so.1`.

## 5. Configure

```bash
cp .env.example .env
```

The defaults work as they are for local development. **Before the service is
reachable from anywhere else, change `OCR_SERVICE_TOKEN`** to a long random
value, for example:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

All settings are listed in the [configuration reference](#configuration-reference).

## 6. Generate the test images

```bash
.venv/bin/python samples/make_samples.py
```

This draws synthetic (fake) IDs into `samples/`. The tests and `verify.sh` use
them. They are generated rather than committed, and they are git-ignored.

## 7. Run it

```bash
./run.sh
```

You should see `ID OCR service on http://127.0.0.1:8000`. Startup takes a few
seconds while the OCR models load. Once `/readyz` answers, it is ready:

```bash
curl http://localhost:8000/readyz        # {"status":"ready"}
```

Then open **http://localhost:8000/docs** for interactive API docs, where you can
try every endpoint from the browser.

`run.sh` options:

```bash
./run.sh                          # development: auto-reload, 127.0.0.1:8000 only
./run.sh --prod                   # no auto-reload, listens on all interfaces
PORT=9000 ./run.sh                # another port
HOST=0.0.0.0 ./run.sh             # dev mode, but reachable from other devices
./run.sh -- --log-level debug     # anything after -- goes to uvicorn
```

The script caps `OMP_NUM_THREADS` at 2 unless you set it, creates `.env` from
the example if it is missing, and always runs from this folder, because
that is where the service reads `.env` from.

### Without run.sh

This is what the script does, and how to start the service on native Windows.

```bash
source .venv/bin/activate              # native Windows: .venv\Scripts\activate
export OMP_NUM_THREADS=2               # Windows PowerShell: $env:OMP_NUM_THREADS=2
uvicorn app.main:app --reload --port 8000
```

#### Native Windows without WSL

Steps 4–7 work in PowerShell with `py -3.13 -m venv .venv` and
`.venv\Scripts\activate`. `run.sh` and `verify.sh` won't run, so use the
manual command above and check the service with the tests or with `/docs`.

## 8. Check that it works

With the server running, in a second terminal:

```bash
./verify.sh                       # end-to-end checks against the running server
.venv/bin/python -m pytest        # the full test suite; no server needed
.venv/bin/ruff check .            # lint
```

`./verify.sh` should end with `all checks passed`. It covers readiness, auth,
extraction, the quality gate, EXIF rotation, MRZ, every document type, two-sided
cards, the National ID QR code, and whether `/healthz` still answers while ten
scans are in flight. If the test hangs at that last step, inference is running on the
event loop. It talks to `localhost:8000` with the token `dev-secret` by default.
Point it elsewhere with `HOST=localhost:9000 OCR_SERVICE_TOKEN=... ./verify.sh`.

---

## Quick start

Assuming Python 3.13 and uv are installed:

```bash
cd id-ocr-service
uv venv --python 3.13
uv pip install -r requirements-dev.txt
uv pip uninstall opencv-python
uv pip install --reinstall --no-deps opencv-python-headless==4.10.0.84
cp .env.example .env
.venv/bin/python samples/make_samples.py
./run.sh                       # then: open http://localhost:8000/docs
```

---

## Configuration reference

Settings are read from `.env` in this folder. **Environment variables override
`.env`**, which is the usual way to configure a container or a CI job. Every
setting except `OMP_NUM_THREADS` uses the `OCR_` prefix. Settings are read once
at startup, so restart after changing one.

| Variable | `.env.example` | What it controls |
| --- | --- | --- |
| `OCR_SERVICE_TOKEN` | `dev-secret` | Shared secret every `/v1/*` call must send as `X-Service-Token`. **Change it.** If unset entirely, the code falls back to `change-me`. |
| `OCR_CORS_ORIGINS` | `["http://localhost:5173","http://127.0.0.1:5173"]` | Browser origins allowed to call the service directly. **A JSON list**, quoted exactly like the default. Use `[]` when only a server calls it. See [API.md → CORS](API.md#cors). |
| `OCR_MAX_UPLOAD_BYTES` | `8388608` (8 MiB) | Largest image accepted, per face. Larger gets a 413. |
| `OCR_MAX_CONCURRENT_INFERENCES` | `2` | How many scans run OCR at once. Extra requests wait their turn. |
| `OMP_NUM_THREADS` | `2` (set by `run.sh`) | CPU threads per scan. Keep `OMP_NUM_THREADS × OCR_MAX_CONCURRENT_INFERENCES` at or below your core count. |
| `OCR_MAX_LONG_EDGE` | `2000` | Images with a longer side than this are shrunk before OCR. Caps the cost of 12 MP phone photos. |
| `OCR_MIN_LONG_EDGE` | `1200` | Smaller images are enlarged to this. Helps with small print. |
| `OCR_TEXT_SCORE_THRESHOLD` | `0.30` | OCR text below this confidence is discarded. |
| `OCR_BLUR_THRESHOLD` | `100.0` | Sharpness gate. Lower lets blurrier images through. |
| `OCR_GLARE_THRESHOLD` | `0.12` | Glare gate (fraction of the image covered by concentrated glare). Higher lets more glare through. The code default when unset is `0.10`. |
| `OCR_REVIEW_CONFIDENCE_THRESHOLD` | `0.85` | Intended threshold below which a field gets flagged for review. Clients currently apply 0.85 themselves; see [API.md](API.md#5-show-the-review-form). |

The blur and glare thresholds are **starting points, not measured values**.
Before real use, calibrate them against 30–50 real captures:

```bash
.venv/bin/python calibrate.py ~/path/to/captures/
```

[HOW-IT-WORKS.md → Before this is used for real](HOW-IT-WORKS.md#before-this-is-used-for-real)
explains how to read its output.

---

## Running it for real

The service is stateless. It holds no database, stores no images, and keeps
nothing between requests. That makes it simple to host. A few things still
matter:

- **Keep it off the public internet.** Put your own backend in front of it and
  let only that backend reach it. See
  [API.md → Production setup](API.md#production-setup-put-your-backend-in-front).
  Bind to a private interface or firewall the port.
- **Set a real `OCR_SERVICE_TOKEN`** and keep it server-side only.
- **Use `./run.sh --prod`**, or `uvicorn app.main:app --host 0.0.0.0 --port 8000`
  under your process manager (systemd, supervisord, a container). Don't use
  `--reload` in production.
- **Prefer one process per machine or container**, and scale out by adding
  more. Each uvicorn worker (`--workers N`) loads its own copy of the models and
  runs its own `OCR_MAX_CONCURRENT_INFERENCES`, so CPU use multiplies:
  `workers × concurrency × OMP_NUM_THREADS` should stay at or below the core count.
- **Health checks:** `GET /healthz` is liveness (the process answers).
  `GET /readyz` is readiness: it returns 503 until the models have loaded,
  which takes a few seconds. Route traffic only after `/readyz` returns 200.
- **Behind a reverse proxy**, raise its request body limit to 20 MB.
  A two-sided scan can carry two 8 MiB images plus form overhead. nginx's
  default `client_max_body_size` is 1 MB.
- **Timeouts:** a scan takes roughly 1 second per face on a modern CPU. Under
  load, requests wait for a free slot, so give callers a timeout of 30 s or more.
- **Images are not persisted.** If that ever changes, make it a deliberate
  decision with encryption at rest and a short retention window.

---

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `pip install` tries to build `numpy` or `onnxruntime` from source, or finds no matching version | The venv is not on Python 3.13. Delete `.venv` and recreate it with `python3.13 -m venv .venv` or `uv venv --python 3.13`. |
| `ImportError: libGL.so.1` on Linux | The GUI build of OpenCV is still installed. Re-run the two OpenCV lines in step 4. |
| `.venv is missing or incomplete` from `run.sh` | Step 4 was not completed, or the venv is somewhere other than `./.venv`. |
| `address already in use` | Something already holds port 8000. Find it with `lsof -i :8000`, or use `PORT=8001 ./run.sh`. |
| Every call returns **401** | The client's `X-Service-Token` does not match `OCR_SERVICE_TOKEN` in `.env`. Restart after changing `.env`. |
| **503** `models are still loading` | Startup has not finished. Wait for `/readyz` to return 200. |
| The browser shows a **CORS error** | The page's origin (scheme + host + port) is not in `OCR_CORS_ORIGINS`, or the value is not valid JSON. See [API.md → CORS](API.md#cors). |
| `OCR_CORS_ORIGINS` makes startup fail with a settings error | The value must be a JSON list: `OCR_CORS_ORIGINS=["https://app.example.com"]`. |
| Every scan comes back `status: "rejected"` with `image_too_blurry` or `too_much_glare` | The quality gates are too strict for your captures. Calibrate them (see above). |
| 400 `could not decode image` from iPhone uploads | The upload is HEIC, which the service can't decode. Have the client re-encode to JPEG first (see [API.md → Preparing images](API.md#preparing-images-on-the-client)). |
| `no sans font found` from `make_samples.py` | Linux without DejaVu fonts: `sudo apt install fonts-dejavu-core`. |
| Tests are skipped with `missing — run python samples/make_samples.py` | The synthetic samples are generated, not committed. Run step 6. |
| The machine crawls during scans | `OMP_NUM_THREADS × OCR_MAX_CONCURRENT_INFERENCES` exceeds the core count. Lower either one. |

---

## Project layout

```
app/
  main.py         routes, startup, auth, threadpool dispatch
  schemas.py      request/response models: the API contract
  documents.py    supported ID types and their fields (add a type here)
  extract.py      turns OCR text into fields
  validate.py     per-field format checks (dates, ID numbers, …)
  preprocess.py   decoding, resizing, blur/glare quality gates
  engine.py       the only module that touches RapidOCR
  qr.py           National ID QR reader
  config.py       settings (OCR_* environment variables)
tests/            pytest suite
samples/          make_samples.py draws synthetic IDs here
calibrate.py      reports blur/glare for real captures, to set the gates
verify.sh         end-to-end checks against a running server
run.sh            starts the server
docs/             this guide, the API guide, design notes
```
