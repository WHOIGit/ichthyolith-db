# Standalone build from the ichthyolith-db/ directory (no Nix required):
#   docker build -t ichthyolith-db .
#   podman build -t ichthyolith-db .
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# git is needed by uv to fetch pinned git dependencies (improv, amplify-*).
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:${PATH}"

# Install dependencies first for Docker layer caching.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --extra service --no-dev --no-install-project

COPY src ./src
COPY scripts ./scripts
RUN uv sync --frozen --extra service --no-dev

COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

EXPOSE 8000

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["api"]
