# One image for the hub server, both playground runtimes and the CLI (a uv workspace).
FROM python:3.12-slim

RUN pip install --no-cache-dir "uv>=0.5,<1"
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1

# Dependencies first (cached layer), then the workspace sources.
COPY pyproject.toml uv.lock ./
COPY server/pyproject.toml server/pyproject.toml
COPY sdk/pyproject.toml sdk/pyproject.toml
COPY playground/pyproject.toml playground/pyproject.toml
COPY deepagent/pyproject.toml deepagent/pyproject.toml
RUN uv sync --frozen --no-dev --all-packages --no-install-workspace

COPY server server
COPY sdk sdk
COPY playground playground
COPY deepagent deepagent
RUN uv sync --frozen --no-dev --all-packages

ENV PATH="/app/.venv/bin:$PATH"
RUN useradd --create-home --uid 10001 app
USER app
CMD ["ctxhub-server"]
