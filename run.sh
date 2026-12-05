#!/usr/bin/env bash
# start the service.
#
#   ./run.sh                        dev: auto-reload, http://127.0.0.1:8000
#   ./run.sh --prod                 no reload, listens on 0.0.0.0
#   HOST=0.0.0.0 PORT=9000 ./run.sh
#   ./run.sh -- --log-level debug   anything after -- goes to uvicorn
#
# runs from this folder, since .env is read from the working directory.

set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd "$ROOT"

die() { printf '%s\n' "$*" >&2; exit 1; }

# keep OMP_NUM_THREADS * OCR_MAX_CONCURRENT_INFERENCES at or below the core count
export OMP_NUM_THREADS=${OMP_NUM_THREADS:-2}

mode=dev
extra=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --prod) mode=prod; shift ;;
    --) shift; extra=("$@"); break ;;
    -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option: $1 (try --help)" ;;
  esac
done

[[ -x .venv/bin/uvicorn ]] ||
  die ".venv is missing or incomplete — follow docs/SETUP.md, step 2."

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "created .env from .env.example — change OCR_SERVICE_TOKEN before exposing this"
fi

PORT=${PORT:-8000}
if [[ $mode == prod ]]; then
  HOST=${HOST:-0.0.0.0}
  args=(--host "$HOST" --port "$PORT")
else
  HOST=${HOST:-127.0.0.1}
  args=(--reload --host "$HOST" --port "$PORT")
fi

echo "ID OCR service on http://$HOST:$PORT  (docs at /docs, OMP_NUM_THREADS=$OMP_NUM_THREADS)"
exec .venv/bin/uvicorn app.main:app "${args[@]}" ${extra[@]+"${extra[@]}"}
