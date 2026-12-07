# syntax=docker/dockerfile:1.7
# One image for every role: docextract api | worker | scheduler | all | migrate | create-admin | doctor | eval
#
#   docker build -t docextract .                                  # runtime image (default target)
#   docker build --build-arg EDITION=community -t docextract:ce . # pure AGPL build: ee/ stripped (D-018)
#   docker build --target dev -t docextract:dev .                 # dev dependencies (compose.yaml)
#
# Runs as UID 10001 and works with a read-only root filesystem plus a tmpfs /tmp.

ARG EDITION=full

# ---- frontend: build the SPA (Node is not part of the runtime image) --------------------------
# The bundle is the same for every architecture: built once on the build machine (no emulation for arm64 images).
FROM --platform=$BUILDPLATFORM node:24-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY frontend/ ./
COPY openapi/ /src/openapi/
RUN npm run build

# ---- base: Python + Tesseract (orientation detection needs the osd data) ----------------------
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH"
# APT_CHECK_DATE=false only for hosts whose clock is wrong ("Release file ... not valid yet").
ARG APT_CHECK_DATE=true
# Apply Bookworm security fixes that were published after the pinned base was built.
RUN apt-get -o Acquire::Check-Date=${APT_CHECK_DATE} update \
    && apt-get install -y --no-install-recommends --only-upgrade libpam-modules libzstd1 zlib1g \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-osd \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 docextract \
    && useradd --system --uid 10001 --gid docextract --no-create-home --home-dir /nonexistent \
       --shell /usr/sbin/nologin docextract \
    && install -d -o docextract -g docextract -m 0750 /data
WORKDIR /app

# ---- build: resolve the locked environment (hash-checked by uv) -------------------------------
FROM base AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.28@sha256:0f36cb9361a3346885ca3677e3767016687b5a170c1a6b88465ec14aefec90aa /uv /usr/local/bin/uv
ARG EDITION
COPY pyproject.toml uv.lock ./
COPY scripts/strip-ee.sh scripts/
COPY backend/ backend/
COPY ee/ ee/
RUN if [ "$EDITION" = "community" ]; then sh scripts/strip-ee.sh; fi
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --all-packages

# ---- dev: adds the dev dependency group; source is bind-mounted by compose.yaml ---------------
FROM build AS dev
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --all-packages
COPY templates/ templates/
COPY eval/seed/ eval/seed/
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["docextract"]
CMD ["all", "--reload"]

# ---- runtime (default) -------------------------------------------------------------------------
FROM base AS runtime
COPY --from=build /app /app
COPY --from=frontend /src/frontend/dist /app/frontend/dist
COPY templates/ /app/templates/
# Synthetic seed documents: the Fake provider's canned answers and `docextract eval` offline.
COPY eval/seed/ /app/eval/seed/
COPY LICENSE LICENSE-EE /app/
ENV DOCEXTRACT_FRONTEND_DIST_DIR=/app/frontend/dist
USER 10001:10001
EXPOSE 8000
VOLUME ["/data"]
ENTRYPOINT ["docextract"]
CMD ["all"]
