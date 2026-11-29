# Stage 1: build the web page. Node is needed only to turn the TypeScript source
# into plain files a browser can load, so it lives in a throwaway stage and never
# ends up in the final image.
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web ./
RUN npm run build

# Stage 2: one image for both the API and the worker; the command decides which one runs.
FROM python:3.12-slim

# uv installs the exact dependency versions recorded in uv.lock.
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    MIGRATIONS_DIR=/app/migrations \
    PATH="/app/.venv/bin:$PATH"

# Dependencies first: this layer is rebuilt only when they change, not on every code edit.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
COPY migrations ./migrations
RUN uv sync --locked --no-dev
COPY --from=web /web/dist ./web/dist

# Files keep the permissions they had on the machine that built the image. Make
# sure the unprivileged user below can read them whatever those were.
RUN chmod -R a+rX /app/src /app/migrations /app/web

# Run as an unprivileged user, not root.
RUN useradd --create-home app
USER app

EXPOSE 8000
# Live stock streams never end by themselves, so on shutdown wait at most 5 seconds
# for open connections before closing them.
CMD ["uvicorn", "drop.main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "5"]
