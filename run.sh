#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Primero instala las dependencias siguiendo README.md."
  exit 1
fi
if [ -f .env ]; then
  set -a
  . ./.env
  set +a
fi
export HF_HUB_DISABLE_TELEMETRY=1
export DO_NOT_TRACK=1
exec .venv/bin/python -m uvicorn whisper_compare.app:app --host 127.0.0.1 --port 8000 --no-access-log
