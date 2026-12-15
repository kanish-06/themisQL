FROM ghcr.io/astral-sh/uv:0.13.15 AS uv-bin

FROM python:3.12-slim-bookworm

COPY --from=uv-bin /uv /uvx /usr/local/bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

COPY . /app

RUN uv sync --frozen --no-dev --all-packages

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin themis \
    && chown -R themis:themis /app

ENV PATH="/app/.venv/bin:$PATH"

USER themis

CMD ["python", "-m", "themis_seed", "--preset", "small"]
