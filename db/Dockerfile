# Local development database: PostgreSQL 17 + pgvector (from the base image) + pg_textsearch.
#
# pg_textsearch is built from source at a pinned release tag, then the build tools are removed
# so they do not stay in the image. To upgrade, change the tag below and rebuild:
#   docker compose build --no-cache db
# Releases: https://github.com/timescale/pg_textsearch/releases
FROM pgvector/pgvector:pg17

# Latest release when this was written (published 2026-12-05). Supports PostgreSQL 17, 18, 19.
ARG PG_TEXTSEARCH_VERSION=v1.6.1

# PG_MAJOR is set by the base image, so the dev headers always match the server.
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        build-essential git ca-certificates "postgresql-server-dev-${PG_MAJOR}"; \
    git clone --depth 1 --branch "${PG_TEXTSEARCH_VERSION}" \
        https://github.com/timescale/pg_textsearch.git /tmp/pg_textsearch; \
    echo "pg_textsearch ${PG_TEXTSEARCH_VERSION} = commit $(git -C /tmp/pg_textsearch rev-parse HEAD)"; \
    make -C /tmp/pg_textsearch; \
    make -C /tmp/pg_textsearch install; \
    test -f "$(pg_config --sharedir)/extension/pg_textsearch.control"; \
    rm -rf /tmp/pg_textsearch; \
    apt-get purge -y --auto-remove build-essential git "postgresql-server-dev-${PG_MAJOR}"; \
    rm -rf /var/lib/apt/lists/*
