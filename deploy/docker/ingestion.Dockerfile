# Ingestion image. Build from the repository root:
#   docker build -f deploy/docker/ingestion.Dockerfile -t lifesci-ingestion .
# A one-shot job (no port). The repository layout is kept under /app and workspace packages stay editable, because the
# code finds migrations, skills and seed files relative to its own source (ADR 0018).

# uv is pinned to the version the lock file was made with. The builder uses the same Python
# image as the runtime stage, so the virtualenv's interpreter path is valid there.
FROM ghcr.io/astral-sh/uv:0.13.15 AS uv

FROM python:3.12-slim AS builder
COPY --from=uv /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app
COPY . /app
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package ingestion

FROM python:3.12-slim AS runtime
RUN useradd --create-home --uid 10001 app
COPY --from=builder --chown=app:app /app /app
COPY --chmod=0755 deploy/docker/entrypoint.sh /entrypoint.sh
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    HOME=/home/app
USER app
ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "ingestion.pipeline"]
