#!/bin/sh
# Create / migrate the database and import the seed (idempotent), then serve API + UI.
set -e
python scripts/init_db.py
exec python -m uvicorn app.main:create_app --factory --app-dir backend \
  --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips='*'
