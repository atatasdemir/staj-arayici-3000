# Containerfile for InternHunt VPS deployment
# Compatible with both Podman and Docker
# https://docs.podman.io/en/latest/tutorials/dockerfile_compatibility.html

FROM python:3.12-slim AS base

# Install uv (the Python package installer used by this project)
# https://docs.astral.sh/uv/
COPY --from=astral/uv:latest /usr/local/bin/uv /usr/local/bin/uv

# Create app directory
WORKDIR /app

# Copy configuration and source code
COPY pyproject.toml uv.lock ./
COPY src/internhunt ./src/internhunt
COPY config.yaml ./

# Install dependencies
RUN --mount=type=cache,target=/root/.cache/pip \
    uv sync --frozen --no-install-project . 2>/dev/null || true

# Install project with its dependencies
RUN --mount=type=cache,target=/root/.cache/pip \
    uv pip install --system -e ".[all]"

# Expose the default port
EXPOSE 8000

# Default command
CMD ["python", "-m", "internhunt", "serve"]

# Useful one-liners for running:
# uv run python -m internhunt serve
# uv run python -m internhunt scrape