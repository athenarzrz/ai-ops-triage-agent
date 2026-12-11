FROM python:3.12-slim

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

COPY pyproject.toml README.md ./
COPY src ./src

RUN uv sync --no-dev

ENV OPS_DB_PATH=/app/data/ai_ops.db
EXPOSE 8010

CMD ["uv", "run", "--no-sync", "ai-ops", "web", "--host", "0.0.0.0", "--port", "8010"]
