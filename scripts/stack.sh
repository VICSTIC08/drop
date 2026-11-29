#!/bin/sh
# Build the image, start the whole system in containers (database, Redis,
# migrations, API, worker) and run the end-to-end smoke test against it.
# Usage: sh scripts/stack.sh
set -e
export PATH="$HOME/.docker/bin:$PATH"

if ! docker compose --profile app up -d --build; then
    echo "stop: the stack did not start. Last log lines:"
    docker compose --profile app ps -a
    docker compose --profile app logs --tail 40 migrate api worker
    exit 1
fi

echo "waiting for the API to answer..."
tries=0
until curl -fsS http://localhost:8000/healthz >/dev/null 2>&1; do
    tries=$((tries + 1))
    if [ "$tries" -gt 45 ]; then
        echo "stop: the API did not come up in 90 seconds. Last log lines:"
        docker compose --profile app ps -a
        docker compose --profile app logs --tail 40 migrate api worker
        exit 1
    fi
    sleep 2
done

uv run python scripts/smoke.py http://localhost:8000
docker compose --profile app ps
echo "done: the full stack is running in containers and the smoke test passed."
