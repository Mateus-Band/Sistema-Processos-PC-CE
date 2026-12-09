FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    SISTEMA_DATA_DIR=/app/data \
    SISTEMA_HOST=0.0.0.0 \
    SISTEMA_PORT=3000

RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-por \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
COPY README.md ./

RUN uv sync --no-dev --no-editable

RUN useradd --create-home --shell /bin/bash pcce && \
    mkdir -p /app/data && \
    chown -R pcce:pcce /app

USER pcce

EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1:3000/healthz || exit 1

CMD ["sistema-policia", "serve"]
