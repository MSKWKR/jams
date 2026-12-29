# Build from the repo root: docker build -f server/Dockerfile .
FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM python:3.15.3-alpine3.25@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b AS base

FROM base AS build
COPY --from=uv /uv /bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /app
COPY server/pyproject.toml server/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM node:26.15.1-alpine3.25@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33 AS app
WORKDIR /src/app
COPY app/package.json app/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --maxsockets=6 --ignore-scripts --no-audit --no-fund
COPY app ./
# CI type-checks; its test files are not in the image.
RUN npx vite build

FROM base
RUN apk upgrade --no-cache && apk add --no-cache ffmpeg chromaprint \
    && command -v ffprobe && command -v fpcalc \
    && python -m pip uninstall -y pip && rm -rf /usr/local/lib/python*/ensurepip \
    && mkdir /data /staging && chown 10001:10001 /data /staging
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    JAMS_DATA=/data JAMS_STAGING_DIR=/staging JAMS_STATIC=/srv/app
WORKDIR /app
COPY --from=build /app/.venv ./.venv
COPY server/jams ./jams
COPY --from=app /src/app/dist /srv/app
USER 10001:10001
EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --start-interval=2s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/health', timeout=4)"]
CMD ["uvicorn","jams.main:app","--host","0.0.0.0","--port","8787","--no-access-log","--no-server-header","--limit-concurrency","64"]
