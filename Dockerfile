# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config
RUN pip install . && useradd --create-home --uid 10001 app && mkdir -p /app/data && chown app /app/data
USER app

# SIGTERM from `docker stop` triggers a graceful shutdown (buffer persisted, clean disconnect).
STOPSIGNAL SIGTERM
ENTRYPOINT ["smartfactory", "--log-format", "json"]
CMD ["--help"]
