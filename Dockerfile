FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONIOENCODING=utf-8 UV_LINK_MODE=copy
# libgomp1 is required by lightgbm
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.11.19 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY scripts ./scripts
COPY config.yaml ./
RUN uv sync --frozen --no-dev

# No keys, no wallets: this image only reads public data and sends Telegram messages.
EXPOSE 9108
CMD ["uv", "run", "--no-dev", "python", "-m", "mca.main"]
