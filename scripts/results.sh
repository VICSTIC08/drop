#!/bin/sh
# Run one experiment from the committed code, rebuild the tables in EXPERIMENTS.md
# and README.md from the result files, and ship both.
# Usage: sh scripts/results.sh <experiment-file> <branch-name> "<commit message>"
# Example: sh scripts/results.sh waitroom docs/waitroom-results "docs: waiting-room results"
set -e
export PATH="$HOME/.docker/bin:$PATH"
if [ -n "$(git status --porcelain)" ]; then
    echo "stop: commit or ship your changes first, so the results are tied to a commit."
    exit 1
fi
docker compose up -d
uv run python -m drop.migrate
uv run python "bench/$1.py"
uv run python bench/table.py --readme
sh scripts/ship.sh "$2" "$3"
