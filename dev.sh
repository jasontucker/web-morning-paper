#!/bin/bash
# Run the paper on this machine only: http://127.0.0.1:7657
cd "$(dirname "$0")"
if [ -f .env ]; then set -a; . ./.env; set +a; fi
export APP_ENV=development DEV_USER=local DATA_DIR=./dev-data
exec .venv/bin/python -W ignore -m uvicorn app.main:app --host 127.0.0.1 --port 7657
