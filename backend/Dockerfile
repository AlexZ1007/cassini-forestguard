FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH"
WORKDIR /app

# dependencies first (cached layer)
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY config.toml ./
COPY src ./src
RUN uv sync --frozen --no-dev

EXPOSE 8000
CMD ["forestguard", "serve", "--host", "0.0.0.0", "--port", "8000"]
