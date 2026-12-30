#!/bin/bash
set -eu
# FastAPI checks the schema before starting workers. Migrations are operator-only.
exec uvicorn api.main:app --host 0.0.0.0 --port 8489
