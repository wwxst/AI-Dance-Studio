#!/usr/bin/env bash
set -e
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
[ -f .env ] || cp .env.example .env
echo "Edit .env with your Sub2API URL and API key, then run: uvicorn app.main:app --host 0.0.0.0 --port 8000"
