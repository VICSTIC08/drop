#!/bin/sh
# Start the databases, apply any new migrations and run every test.
# Usage: sh scripts/check.sh
set -e
export PATH="$HOME/.docker/bin:$PATH"
docker compose up -d
uv sync
uv run python -m drop.migrate
uv run pytest -q
